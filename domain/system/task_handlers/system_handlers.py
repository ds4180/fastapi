"""
============================================================================
[시스템·업무 자율신경계 비동기 태스크 핸들러 (domain/system/task_handlers/system_handlers.py)]
============================================================================
- WEB_PUSH, DISPATCH_AUTO_ANNOUNCE, DYNAMIC_GROUP_REFRESH,
  SYSTEM_WATCHDOG_INSPECTION, DATA_RETENTION_GC, CHECK_MINIAPP_ALARMS 핸들러 전담
"""

import asyncio
from datetime import datetime
import logging

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from models import SystemTask

logger = logging.getLogger("task_worker.system")


def _process_pending_miniapp_alarms_sync(db: Session) -> tuple[int, list[int], datetime]:
    """미니앱 알람 DB 조회 + 동기 Web Push 발송 + 커밋 (워커 스레드풀 실행)"""
    from domain.push.push_service import send_push_to_user
    from models.miniapp import MiniappItem

    now = datetime.now()
    pending_alarms = (
        db.query(MiniappItem)
        .filter(
            MiniappItem.category == "ALARM",
            MiniappItem.status == "PENDING",
            MiniappItem.target_time.is_not(None),
            MiniappItem.target_time <= now,
        )
        .all()
    )

    triggered_count = 0
    notified_user_ids: set[int] = set()
    for alarm in pending_alarms:
        ep = dict(alarm.extra_payload or {})
        if ep.get("triggered_at"):
            continue

        target_user_id = alarm.receiver_id or alarm.sender_id
        if not target_user_id:
            continue

        alarm_title = alarm.title or "리마인더 알람"
        if not alarm_title.startswith("⏰"):
            alarm_title = f"⏰ [리마인더] {alarm_title}"

        try:
            send_push_to_user(
                user_id=target_user_id,
                title=alarm_title,
                body=alarm.content,
                url=alarm.link or "/v1/pages/miniapps?tab=alarm",
                db=db,
            )
        except Exception as pe:
            logger.warning(f"⚠️ [알람 푸시 실패] user={target_user_id}: {pe}")

        ep["triggered_at"] = now.isoformat()
        alarm.extra_payload = ep
        flag_modified(alarm, "extra_payload")
        triggered_count += 1
        notified_user_ids.add(int(target_user_id))

    if triggered_count > 0:
        db.commit()

    return triggered_count, sorted(notified_user_ids), now


def register_system_handlers(register_handler) -> None:
    @register_handler("WEB_PUSH")
    def handle_web_push(task: SystemTask, db: Session):
        """SystemTask 큐 기반 웹 푸시 순차 발송 처리기"""
        from domain.push.push_service import execute_web_push_task

        res = execute_web_push_task(task.payload or {}, db)
        task.progress_pct = 100
        return res

    @register_handler("DISPATCH_AUTO_ANNOUNCE")
    def handle_dispatch_auto_announce(task: SystemTask, db: Session):
        """명일 배차 자동 고지 시각(D-1 xx:yy) 감시 및 자동 확정·알림 발송"""
        from domain.v1.dispatch.dispatch_service import check_and_run_auto_announce

        res = check_and_run_auto_announce(db)
        task.progress_pct = 100
        return res

    @register_handler("DYNAMIC_GROUP_REFRESH")
    def handle_dynamic_group_refresh(task: SystemTask, db: Session):
        """휴무자·근무자·노선별 배차 동적 타겟 그룹 자동 연산 갱신"""
        from domain.system.group_service import calculate_and_refresh_dynamic_groups
        from redis_config import rd

        logger.info("👥 동적 타겟 그룹 실시간 자동 연산을 시작합니다...")
        results = calculate_and_refresh_dynamic_groups(db, rd)
        task.progress_pct = 100
        return {"status": "finished", "results": results}

    @register_handler("SYSTEM_WATCHDOG_INSPECTION")
    def handle_watchdog_inspection(task: SystemTask, db: Session):
        """시스템 Watchdog 이상 징후 종합 점검 및 자동 경보"""
        from domain.system.watchdog_service import run_watchdog_inspection

        logger.info("⚡ 시스템 Watchdog 자율 점검을 수행합니다...")
        report = run_watchdog_inspection(db)
        task.progress_pct = 100
        return report

    @register_handler("DATA_RETENTION_GC")
    def handle_data_retention_gc(task: SystemTask, db: Session):
        """시스템 데이터 보존 기간 초과 데이터 및 Redis 메모리 자동 정리"""
        from domain.system.retention_service import run_data_retention_gc
        from redis_config import rd

        logger.info("🧹 시스템 데이터 가비지 컬렉션(GC)을 수행합니다...")
        report = run_data_retention_gc(db, rd)
        task.progress_pct = 100
        return report

    @register_handler("CHECK_MINIAPP_ALARMS")
    async def handle_check_miniapp_alarms(task: SystemTask, db: Session):
        """미니앱 예약 알람 1분 주기 감시 및 Web Push / WebSocket 실시간 발송"""
        from domain.ws.ws_service import manager

        triggered_count, notified_user_ids, now = await asyncio.to_thread(
            _process_pending_miniapp_alarms_sync, db
        )

        if triggered_count > 0 and notified_user_ids:
            try:
                await manager.send_to_users(
                    notified_user_ids,
                    {
                        "type": "MINIAPP_UPDATE",
                        "category": "ALARM",
                        "triggered_count": triggered_count,
                    },
                )
            except Exception as we:
                logger.warning(f"⚠️ [알람 웹소켓 타겟 전송 실패]: {we}")

        logger.info(
            f"⏰ 미니앱 알람 정기 감시 완료: {triggered_count}건 발송 처리됨 (기준시각: {now.strftime('%H:%M:%S')})"
        )
        task.progress_pct = 100
        return {"status": "finished", "triggered_count": triggered_count, "checked_at": now.isoformat()}
