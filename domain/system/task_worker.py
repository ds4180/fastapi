import asyncio
import inspect
import logging
import os
import traceback
import uuid
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_

from models import SystemTask
from database import SessionLocal
from domain.system.task_service import enqueue_task, calculate_next_scheduled_at
from domain.system.task_handlers import register_builtin_handlers

# 로깅 설정
logger = logging.getLogger("task_worker")
logger.setLevel(logging.INFO)

# --- [재사용성 포인트] 태스크 핸들러 등록소 ---
TASK_HANDLERS = {}


def register_handler(task_type: str):
    def decorator(func):
        TASK_HANDLERS[task_type] = func
        return func
    return decorator


# 도메인별 내장 핸들러 일괄 등록 (system_handlers + media_handlers)
register_builtin_handlers(register_handler)

# --- [핵심 엔진] 단일 태스크 처리기 & 워커 루프 ---

def _schedule_next_recurrence(
    db: Session,
    task: SystemTask,
    base_time: datetime | None = None,
    reason: str = "완료",
) -> SystemTask | None:
    """
    [반복 태스크 자율 재발행 헬퍼 (Self-Reissuing Loop)]
    성공(SUCCESS)·영구실패(FAILED)·고착회수(Stuck FAILED) 어느 경로로 마감되더라도
    정기 스케줄(cron_expression / repeat_interval)이 영구 단절되지 않도록 차기 회차를 예약합니다.
    """
    if not (task.cron_expression or task.repeat_interval):
        return None

    ref_time = base_time or datetime.now()
    next_time = calculate_next_scheduled_at(
        cron_expr=task.cron_expression,
        interval_sec=task.repeat_interval,
        base_time=ref_time,
    )
    if not next_time:
        return None

    # 차기 회차 고유키 발급 (기존 static 키로 인한 DB UNIQUE 충돌 및 차기 생성 누락 방지)
    next_unique_key = None
    if task.unique_key:
        base_parts = task.unique_key.split(":")
        base_key = ":".join(base_parts[:2]) if len(base_parts) >= 2 else task.unique_key
        next_unique_key = f"{base_key}:{next_time.strftime('%Y%m%d%H%M%S')}"

    next_task = enqueue_task(
        db=db,
        task_type=task.task_type,
        payload=task.payload,
        priority=task.priority,
        scheduled_at=next_time,
        cron_expression=task.cron_expression,
        repeat_interval=task.repeat_interval,
        unique_key=next_unique_key,
        parent_id=task.id,
        created_by=task.created_by,
        tags=task.tags,
        max_retries=task.max_retries,
        timeout_sec=task.timeout_sec,
    )
    logger.info(
        f"🔄 [자가치유/{reason}] 반복 태스크 차기 발행 완료: "
        f"ID={task.id} ({task.task_type}) -> 차기 예약={next_time} (Key: {next_unique_key})"
    )
    return next_task


def reclaim_stuck_tasks(db: Session) -> int:
    """
    [워커락 자동 회수기 (Stuck Task Auto-Reclaim)]
    워커 프로세스 비정상 종료(컨테이너 재시작, OOM 등)로 인해
    장시간 RUNNING 상태로 고착된 태스크를 감지하여 자동 복구합니다.
    """
    from domain.system.task_policy_service import get_cached_task_settings

    settings = get_cached_task_settings(db)
    default_timeout = int(settings.get("default_timeout_sec", 300))
    now = datetime.now()
    running_tasks = db.query(SystemTask).filter(SystemTask.status == "RUNNING").all()
    reclaimed_count = 0

    for task in running_tasks:
        timeout_sec = task.timeout_sec or default_timeout
        task_timeout = timedelta(seconds=timeout_sec)
        started = task.started_at or task.scheduled_at or now
        elapsed = now - started

        if elapsed > task_timeout:
            logger.warning(
                f"🚨 [워커락 감지] 고착된 RUNNING 태스크 회수: ID={task.id} ({task.task_type}), "
                f"경과={int(elapsed.total_seconds())}초, 타임아웃={timeout_sec}초"
            )
            task.retry_count += 1
            if task.retry_count >= task.max_retries:
                task.status = "FAILED"
                task.completed_at = now
                task.error_log = f"워커 비정상 종료 또는 타임아웃 초과로 고착됨 (경과: {int(elapsed.total_seconds())}초)"
                logger.error(f"❌ [워커락 회수] 최대 재시도 초과로 FAILED 마감: ID={task.id}")

                # 🌟 반복 작업인 경우 시스템 순환 루프가 멈추지 않도록 차기 회차 예약 자동 발행!
                _schedule_next_recurrence(db, task, base_time=now, reason="고착 실패")
            else:
                task.status = "PENDING"
                task.worker_id = None
                task.scheduled_at = now
                task.error_log = f"워커 비정상 종료 감지로 인한 자동 재시도 예약 (시도 {task.retry_count}/{task.max_retries})"
                logger.info(f"🔄 [워커락 회수] PENDING 복귀 및 즉시 재실행 예약: ID={task.id}")

            reclaimed_count += 1

    if reclaimed_count > 0:
        db.commit()

    return reclaimed_count


def _claim_next_task_sync(db: Session, worker_id: str) -> tuple[SystemTask | None, int | None, str | None, int]:
    """다음 실행 대기 태스크를 안전하게 선점(SKIP LOCKED)하고 RUNNING으로 전환합니다. (워커 스레드 실행)"""
    from domain.system.task_policy_service import get_cached_task_settings

    query = db.query(SystemTask).filter(
        and_(
            SystemTask.status == "PENDING",
            SystemTask.scheduled_at <= datetime.now()
        )
    ).order_by(SystemTask.priority.asc(), SystemTask.created_at.asc())

    # PostgreSQL 다중 워커 환경에서는 SKIP LOCKED 적용
    if db.bind and db.bind.dialect.name == "postgresql":
        task = query.with_for_update(skip_locked=True).first()
    else:
        task = query.first()

    if not task:
        return None, None, None, 300

    cfg = get_cached_task_settings(db)
    default_timeout = int(cfg.get("default_timeout_sec", 300))
    eff_timeout = max(1, int(task.timeout_sec or default_timeout))

    task.status = "RUNNING"
    task.started_at = datetime.now()
    task.worker_id = worker_id
    db.commit()
    return task, task.id, task.task_type, eff_timeout


def _mark_missing_handler_sync(db: Session, task: SystemTask, task_id: int, task_type: str) -> None:
    task.status = "FAILED"
    task.completed_at = datetime.now()
    task.error_log = f"처리기를 찾을 수 없는 작업 타입입니다: {task_type}"
    db.commit()
    logger.error(f"❌ 작업 타입 미존재 오류: {task_id} ({task_type})")


def _finalize_task_success_sync(db: Session, task_id: int, worker_id: str, result_data) -> bool:
    """
    태스크 성공 마감 전 소유권(status=='RUNNING' & worker_id 일치)을 재확인합니다.
    이미 타임아웃/회수되어 소유권을 상실한 좀비 실행이 뒤늦게 완료된 경우,
    SUCCESS 덮어쓰기 및 중복 반복 스케줄 발행을 차단합니다.
    """
    fresh_task = db.query(SystemTask).filter(SystemTask.id == task_id).first()
    if not fresh_task or fresh_task.status != "RUNNING" or fresh_task.worker_id != worker_id:
        logger.warning(
            f"⚠️ [소유권 상실 무시] 이미 회수되었거나 다른 워커가 점유한 태스크 완료 결과 폐기: "
            f"ID={task_id}, expected_worker={worker_id}, "
            f"actual_status={getattr(fresh_task, 'status', None)}, actual_worker={getattr(fresh_task, 'worker_id', None)}"
        )
        return False

    is_cancelled = isinstance(result_data, dict) and result_data.get("status") == "cancelled"
    fresh_task.status = "CANCELLED" if is_cancelled else "SUCCESS"
    fresh_task.result = result_data or {}
    fresh_task.completed_at = datetime.now()
    fresh_task.progress_pct = 100
    if is_cancelled:
        logger.info(f"🚫 작업 취소 마감: {fresh_task.id} ({fresh_task.task_type})")
    else:
        logger.info(f"✅ 작업 완료: {fresh_task.id} ({fresh_task.task_type})")

    # 🔄 반복 태스크인 경우 자율 재발행 (Self-Reissuing Loop)
    if not is_cancelled:
        _schedule_next_recurrence(db, fresh_task, base_time=datetime.now(), reason="정상 완료")
    db.commit()
    return True


def _finalize_task_failure_sync(db: Session, task_id: int, error_tb: str) -> None:
    db.rollback()
    # 🌟 세션 롤백 후 깨끗한 상태에서 태스크를 새로 조회(reload)하여 detached 에러 및 상태 유실 방어
    failed_task = db.query(SystemTask).filter(SystemTask.id == task_id).first()
    if not failed_task:
        return

    failed_task.retry_count += 1
    failed_task.error_log = error_tb
    failed_task.worker_id = None
    if failed_task.retry_count >= failed_task.max_retries:
        now_failed = datetime.now()
        failed_task.status = "FAILED"
        failed_task.completed_at = now_failed
        logger.error(f"❌ 작업 영구 실패 (최대 재시도 초과): {failed_task.id} ({failed_task.task_type})")

        # 🌟 반복 스케줄은 일시 장애로 영구 실패하더라도 다음 회차가 끊기지 않도록 자가치유 예약!
        try:
            _schedule_next_recurrence(db, failed_task, base_time=now_failed, reason="오류 마감")
        except Exception as re_err:
            logger.error(f"🚨 [자가치유 실패] 차기 반복 태스크 예약 오류 (ID={failed_task.id}): {re_err}")

        db.commit()
        try:
            from domain.system.watchdog_service import check_and_alert_task_failure
            check_and_alert_task_failure(db, failed_task_id=failed_task.id)
        except Exception as we:
            logger.warning(f"⚠️ Watchdog 경보 트리거 오류: {we}")
    else:
        # 동적 정책 기반 지수 백오프 적용
        from domain.system.task_policy_service import get_cached_task_settings

        cfg = get_cached_task_settings(db)
        base_sec = int(cfg.get("retry_backoff_base_sec", 10))
        max_sec = int(cfg.get("retry_backoff_max_sec", 300))
        delay_sec = min(max_sec, (2 ** failed_task.retry_count) * base_sec)
        failed_task.scheduled_at = datetime.now() + timedelta(seconds=delay_sec)
        failed_task.status = "PENDING"
        logger.warning(
            f"⚠️ 작업 재시도 예약 (시도 {failed_task.retry_count}/{failed_task.max_retries}, "
            f"{delay_sec}초 후): ID={failed_task.id}"
        )
        db.commit()


def _finalize_timeout_isolated_sync(bind, task_id: int, timeout_msg: str) -> None:
    """
    타임아웃 시 기존 db 세션을 건드리지 않고 독립 세션을 열어 실패/재시도를 안전 기록합니다.
    (백그라운드 스레드가 기존 db를 아직 점유 중일 수 있는 레이스 컨디션 원천 차단)
    """
    from sqlalchemy.orm import sessionmaker

    isolated_db = sessionmaker(autocommit=False, autoflush=False, bind=bind)() if bind is not None else SessionLocal()
    try:
        _finalize_task_failure_sync(isolated_db, task_id, timeout_msg)
    finally:
        isolated_db.close()


async def process_next_task(db: Session, worker_id: str) -> bool:
    """
    [단일 태스크 안전 선점 및 실행기]
    - 분산 환경 안전 선점 (PostgreSQL: FOR UPDATE SKIP LOCKED)
    - 동기(def) 핸들러 및 모든 동기 DB 작업은 asyncio.to_thread로 격리 실행하여
      FastAPI 메인 이벤트 루프 프리징을 원천 차단합니다.
    - asyncio.wait_for로 태스크별 timeout_sec 실행 제한을 강제하여 단일 루프 데드락을 방지합니다.
    - 성공 시: 소유권 검증 후 SUCCESS 처리 및 자율 순환 루프(Cron/Interval 차기 작업 자동 발행)
    - 실패/타임아웃 시: 지수 백오프(Exponential Backoff) 기반 scheduled_at 연기 또는 FAILED 마감(+반복 작업 차기 예약 자가치유)
    - 반환값: 작업을 하나라도 처리했으면 True, 처리할 작업이 없었으면 False
    """
    task, task_id, task_type, eff_timeout = await asyncio.to_thread(_claim_next_task_sync, db, worker_id)
    if not task or task_id is None or task_type is None:
        return False

    logger.info(f"⚙️  작업 시작 [{worker_id}]: {task_type} (ID: {task_id}, timeout={eff_timeout}s)")

    handler = TASK_HANDLERS.get(task_type)
    if not handler:
        await asyncio.to_thread(_mark_missing_handler_sync, db, task, task_id, task_type)
        return True

    try:
        if inspect.iscoroutinefunction(handler):
            coro = handler(task, db)
        else:
            coro = asyncio.to_thread(handler, task, db)

        result_data = await asyncio.wait_for(coro, timeout=eff_timeout)
        await asyncio.to_thread(_finalize_task_success_sync, db, task_id, worker_id, result_data)
        return True

    except asyncio.TimeoutError:
        timeout_msg = f"태스크 실행 타임아웃 초과 (제한: {eff_timeout}초, 워커: {worker_id}, 타입: {task_type})"
        logger.error(f"⏱️ [타임아웃 강제 중단] ID={task_id} ({task_type}) - {eff_timeout}초 초과")
        bind = db.get_bind() if hasattr(db, "get_bind") else db.bind
        await asyncio.to_thread(_finalize_timeout_isolated_sync, bind, task_id, timeout_msg)
        return True

    except Exception:
        error_tb = traceback.format_exc()
        await asyncio.to_thread(_finalize_task_failure_sync, db, task_id, error_tb)
        return True


def _startup_reclaim_sync() -> int:
    init_db = SessionLocal()
    try:
        return reclaim_stuck_tasks(init_db)
    finally:
        init_db.close()


def _poll_preflight_sync(do_reclaim: bool) -> dict:
    """동적 설정 조회 및 주기적 고착 태스크 회수 (단기 세션 오픈 후 즉시 반납)"""
    from domain.system.task_policy_service import get_cached_task_settings

    db = SessionLocal()
    try:
        cfg = get_cached_task_settings(db)
        if do_reclaim:
            reclaim_stuck_tasks(db)
        return {
            "worker_enabled": bool(cfg.get("worker_enabled", True)),
            "poll_sleep_sec": max(1, int(cfg.get("worker_poll_interval_sec", 2))),
            "reclaim_interval_sec": max(10, int(cfg.get("reclaim_check_interval_sec", 60))),
        }
    finally:
        db.close()


async def run_task_worker():
    """[워커 엔진] 동적 정책(가동/일시정지, 폴링 주기, 고착 감시 주기)에 따라 동작하는 자율 루프"""
    worker_id = f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    logger.info(f"🚀 시스템 태스크 워커(v3.6 스레드풀 격리) 가동 시작! (Worker ID: {worker_id})")

    try:
        recovered = await asyncio.to_thread(_startup_reclaim_sync)
        if recovered > 0:
            logger.info(f"✨ [워커 기동 회수] 잔여 고착 태스크 {recovered}건 안전 복구 완료")
    except Exception as ie:
        logger.warning(f"⚠️ 초기 고착 태스크 회수 실패: {ie}")

    last_reclaim_check = datetime.now()
    reclaim_interval_sec = 60

    while True:
        poll_sleep_sec = 2
        try:
            now_check = datetime.now()
            do_reclaim = (now_check - last_reclaim_check).total_seconds() >= reclaim_interval_sec
            if do_reclaim:
                last_reclaim_check = now_check

            preflight = await asyncio.to_thread(_poll_preflight_sync, do_reclaim)
            poll_sleep_sec = preflight["poll_sleep_sec"]
            reclaim_interval_sec = preflight["reclaim_interval_sec"]

            # 일시정지(worker_enabled=False) 상태면 DB 커넥션을 점유하지 않고 대기
            if not preflight["worker_enabled"]:
                await asyncio.sleep(max(2, poll_sleep_sec))
                continue

            db = SessionLocal()
            try:
                processed = await process_next_task(db, worker_id)
            finally:
                db.close()

            if not processed:
                await asyncio.sleep(poll_sleep_sec)
                continue
        except Exception as global_e:
            logger.error(f"🚨 워커 엔진 오류: {str(global_e)}")
            await asyncio.sleep(5)

        await asyncio.sleep(0.1)
