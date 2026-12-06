"""
통합 원장(post_service_entry) · 페이지 위젯 보안 · Split-Brain 해소 회귀 테스트
"""

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from domain.page import page_service
from domain.system import widget_policy_service
from domain.v1.board import board_crud
from domain.v1.reaction import reaction_service
from domain.v1.read_receipt import read_receipt_service
from domain.v1.service_entry import service_entry_service
from models import AuditLog, Base, BoardConfig, Page, Post, PostServiceEntry, User, UserProfile


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _create_user(db, username: str, rank: int = 1, is_active: bool = True) -> User:
    user = User(
        username=username,
        password="hashed-password",
        email=f"{username}@example.com",
        real_name=username,
    )
    db.add(user)
    db.flush()
    profile = UserProfile(
        user_id=user.id,
        rank_level=rank,
        is_active=is_active,
        secondary_groups=[],
    )
    db.add(profile)
    db.commit()
    db.refresh(user)
    return user


def test_page_widgets_persist_in_service_entry_and_only_critical_events_audit(db_session):
    user = _create_user(db_session, "member1", rank=2)
    admin = _create_user(db_session, "approver1", rank=4)

    # 1) 일반 토글(bookmark, reaction)은 post_service_entry(host_type='page')에 저장되고 AuditLog 스팸 금지
    bm_res = page_service.upsert_page_widget_entry(
        db=db_session,
        service_id="bookmark",
        entry_key="page_test_bm",
        current_user=user,
        value_str="BOOKMARKED",
        title="테스트 북마크",
    )
    assert bm_res["bookmarked"] is True
    assert bm_res["total_count"] == 1

    stored = (
        db_session.query(PostServiceEntry)
        .filter(
            PostServiceEntry.host_type == "page",
            PostServiceEntry.host_key == "page_test_bm",
            PostServiceEntry.service_id == "bookmark",
            PostServiceEntry.user_id == user.id,
        )
        .first()
    )
    assert stored is not None

    bm_audits = db_session.query(AuditLog).filter(AuditLog.resource_id == "page_test_bm").count()
    assert bm_audits == 0

    # 2) 결재(approval)는 서버측 최소 등급(Lv.4) 강제: rank=2 차단, rank=4 허용 + AuditLog 기록
    with pytest.raises(HTTPException) as exc:
        page_service.submit_page_approval(
            db=db_session,
            approval_key="doc_approval_1",
            status_value="APPROVED",
            comment="셀프 승인 시도",
            title="결재 테스트",
            current_user=user,
        )
    assert exc.value.status_code == 403

    app_res = page_service.submit_page_approval(
        db=db_session,
        approval_key="doc_approval_1",
        status_value="APPROVED",
        comment="정식 승인",
        title="결재 테스트",
        current_user=admin,
    )
    assert app_res["latest_status"] == "APPROVED"
    assert app_res["counts"]["APPROVED"] == 1
    assert db_session.query(AuditLog).filter(AuditLog.action == "PAGE_APPROVAL").count() == 1


def test_page_widget_enforces_page_slug_access_control(db_session):
    low_user = _create_user(db_session, "staff1", rank=1)
    exec_user = _create_user(db_session, "exec1", rank=7)

    secret_page = Page(
        slug="exec-only-report",
        title="임원 전용 보고서",
        content="<p>기밀</p>",
        content_json={},
        status="PUBLISHED",
        is_active=True,
        min_rank=7,
        allow_groups=[],
        deny_groups=[],
    )
    db_session.add(secret_page)
    db_session.commit()

    with pytest.raises(HTTPException) as exc:
        page_service.get_page_widget_entry(
            db=db_session,
            service_id="vote",
            entry_key="secret_vote",
            current_user=low_user,
            page_slug="exec-only-report",
        )
    assert exc.value.status_code == 403

    res = page_service.upsert_page_widget_entry(
        db=db_session,
        service_id="vote",
        entry_key="secret_vote",
        current_user=exec_user,
        value_str="찬성",
        payload={"choices": ["찬성"]},
        page_slug="exec-only-report",
    )
    assert res["counts"]["찬성"] == 1


def test_board_list_like_and_read_use_unified_service_entry_and_filter_inactive_users(db_session):
    author = _create_user(db_session, "author1", rank=2, is_active=True)
    reader = _create_user(db_session, "reader1", rank=2, is_active=True)
    _create_user(db_session, "inactive1", rank=2, is_active=False)
    _create_user(db_session, "guest0", rank=0, is_active=True)

    board = BoardConfig(
        slug="notice-test",
        name="공지 테스트",
        min_read_rank=1,
        min_write_rank=1,
        allow_groups=[],
        deny_groups=[],
    )
    db_session.add(board)
    db_session.flush()

    post = Post(
        board_id=board.id,
        board_seq=1,
        user_id=author.id,
        title="통합 원장 테스트 글",
        content="<p>내용</p>",
        content_json={},
    )
    db_session.add(post)
    db_session.commit()

    reaction_service.toggle_reaction(db_session, post.id, "like", reader)
    read_receipt_service.ensure_post_read_recorded(db_session, post.id, reader.id)

    total, items = board_crud.get_post_list(db_session, board.id, user=reader)
    assert total == 1
    assert items[0]["like_count"] == 1
    assert items[0]["is_read"] is True

    # 미열람자 모수에서 비활성(is_active=False) 및 미승인(rank=0) 계정은 제외되어야 함
    receipt = read_receipt_service.get_read_receipt_summary(db_session, post.id, reader)
    unread_names = {u["username"] for u in receipt["unread_users"]}
    assert "author1" in unread_names
    assert "inactive1" not in unread_names
    assert "guest0" not in unread_names

    # 서명 서비스 역시 동일한 활성 모수 기준 적용
    sig = service_entry_service.get_service_entry_summary(db_session, "signature", post.id, reader)
    unsigned_names = {u["username"] for u in sig["unsigned_users"]}
    assert "inactive1" not in unsigned_names
    assert "guest0" not in unsigned_names


def test_widget_default_props_do_not_collide_keys(db_session):
    policies = widget_policy_service.get_widget_policies(db_session)
    by_id = {w["widget_id"]: w for w in policies}
    for wid in ("read-confirm", "biometric-confirm", "approval", "reaction", "attendance", "vote", "rating", "bookmark", "subscribe", "share", "report"):
        assert "key" not in by_id[wid]["default_props"], f"{wid} should not hardcode default key"


def test_multi_emoji_reactions_and_reactors_list(db_session):
    u1 = _create_user(db_session, "emoji_u1", rank=2)
    u2 = _create_user(db_session, "emoji_u2", rank=2)

    board = BoardConfig(
        slug="emoji-test",
        name="표정 테스트",
        min_read_rank=1,
        min_write_rank=1,
        allow_groups=[],
        deny_groups=[],
    )
    db_session.add(board)
    db_session.flush()

    post = Post(
        board_id=board.id,
        board_seq=1,
        user_id=u1.id,
        title="표정짓기 테스트 글",
        content="<p>본문</p>",
        content_json={},
    )
    db_session.add(post)
    db_session.commit()

    # 게시판: u1 -> ok, u2 -> sad -> angry 변경 -> 토글 해제
    res1 = reaction_service.toggle_reaction(db_session, post.id, "ok", u1)
    assert res1["my_reaction"] == "ok"
    assert res1["counts"]["ok"] == 1
    assert res1["total"] == 1
    assert len(res1["reactors"]) == 1
    assert res1["reactors"][0]["reaction_type"] == "ok"

    res2 = reaction_service.toggle_reaction(db_session, post.id, "sad", u2)
    assert res2["counts"] == {"ok": 1, "sad": 1}
    assert res2["total"] == 2
    assert len(res2["reactors"]) == 2

    res3 = reaction_service.toggle_reaction(db_session, post.id, "angry", u2)
    assert res3["my_reaction"] == "angry"
    assert res3["counts"] == {"ok": 1, "angry": 1}

    res4 = reaction_service.toggle_reaction(db_session, post.id, "angry", u2)
    assert res4["my_reaction"] is None
    assert res4["counts"] == {"ok": 1}
    assert res4["total"] == 1

    # 페이지 위젯: dislike 및 reactors 반환 검증
    page_res = page_service.upsert_page_widget_entry(
        db=db_session,
        service_id="reaction",
        entry_key="page_emoji_1",
        current_user=u1,
        value_str="dislike",
        title="표정 위젯 테스트",
    )
    assert page_res["my_reaction"] == "dislike"
    assert page_res["counts"]["dislike"] == 1
    assert page_res["total"] == 1
    assert page_res["reactors"][0]["user_id"] == u1.id
    assert page_res["reactors"][0]["reaction_type"] == "dislike"


def test_l3_admin_dashboard_access_with_delegated_app(db_session):
    from domain.v1.admin.routers.dashboard_router import (
        evaluate_admin_dashboard_access,
        evaluate_admin_path_access,
    )
    from domain.v1.admin.routers.menu_admin_router import filter_menu_tree
    from models import Menu
    from models.system import AppRegistry

    l3_user = _create_user(db_session, "l3_mgr", rank=3)
    l2_user = _create_user(db_session, "l2_staff", rank=2)

    db_session.add_all([
        AppRegistry(
            app_id="dashboard",
            name="매니져 페이지",
            title="매니져 페이지",
            app_type="SYSTEM",
            frontend_route="/v1/admin",
            min_read_rank=4,
            min_write_rank=4,
            allow_groups=[],
            deny_groups=[],
            is_active=True,
        ),
        AppRegistry(
            app_id="alerts",
            name="알림 관리",
            title="알림 관리",
            app_type="SYSTEM",
            frontend_route="/v1/admin/alerts",
            min_read_rank=3,
            min_write_rank=3,
            allow_groups=[],
            deny_groups=[],
            is_active=True,
        ),
        AppRegistry(
            app_id="apps",
            name="앱 설치 등록",
            title="앱 설치 등록",
            app_type="SYSTEM",
            frontend_route="/v1/admin/apps",
            min_read_rank=9,
            min_write_rank=9,
            allow_groups=[],
            deny_groups=[],
            is_active=True,
        ),
    ])
    db_session.add_all([
        Menu(title="관제탑", link_type="SYSTEM", app_id="dashboard", app_instance_id=-1, min_rank=0, order=1, is_visible=True),
        Menu(title="알림관리", link_type="SYSTEM", app_id="alerts", app_instance_id=-1, min_rank=0, order=2, is_visible=True),
        Menu(title="앱관리", link_type="SYSTEM", app_id="apps", app_instance_id=-1, min_rank=0, order=3, is_visible=True),
    ])
    db_session.commit()

    # 1) L3는 위임 앱(alerts) 보유로 /v1/admin 및 /v1/admin/alerts 허용
    res_l3 = evaluate_admin_dashboard_access(db_session, l3_user)
    assert res_l3["can_access_admin"] is True
    assert res_l3["reason"] == "delegated_app"
    assert "alerts" in res_l3["accessible_apps"]

    p_alerts = evaluate_admin_path_access(db_session, l3_user, "/v1/admin/alerts")
    assert p_alerts["can_access_path"] is True
    assert p_alerts["target_app_id"] == "alerts"

    # 2) 하위 경로(/v1/admin/apps/board/instances)도 최장 접두사 매칭으로 apps 권한(Lv.9) 차단
    p_apps_sub = evaluate_admin_path_access(db_session, l3_user, "/v1/admin/apps/board/instances")
    assert p_apps_sub["can_access_path"] is False
    assert p_apps_sub["target_app_id"] == "apps"
    assert p_apps_sub["path_reason"] == "insufficient"

    # 3) L2는 위임 앱 없음 -> /v1/admin 차단
    res_l2 = evaluate_admin_dashboard_access(db_session, l2_user)
    assert res_l2["can_access_admin"] is False
    assert res_l2["reason"] == "insufficient"

    # 4) 메뉴 필터도 AppRegistry 권한과 동기화: L3에게 Menu.min_rank=0이어도 apps 메뉴는 숨김
    root_menus = db_session.query(Menu).filter(Menu.parent_id == None).all()
    l3_menus = filter_menu_tree(root_menus, l3_user, db_session, bypass_auth=False)
    l3_app_ids = {m["app_id"] for m in l3_menus}
    assert "dashboard" in l3_app_ids
    assert "alerts" in l3_app_ids
    assert "apps" not in l3_app_ids

    l2_menus = filter_menu_tree(root_menus, l2_user, db_session, bypass_auth=False)
    assert l2_menus == []


def test_protected_media_inherits_document_permissions(db_session):
    from domain.media.media_policy_service import can_user_read_asset
    from models import MediaAsset

    u1 = _create_user(db_session, "staff_l1", rank=1)
    u2 = _create_user(db_session, "staff_l2", rank=2)
    u7 = _create_user(db_session, "exec_l7", rank=7)

    pub_page = Page(
        slug="public-notice",
        title="공개 안내",
        content="<p>공개</p>",
        content_json={},
        status="PUBLISHED",
        is_active=True,
        min_rank=0,
        allow_groups=[],
        deny_groups=[],
    )
    exec_page = Page(
        slug="exec-secret",
        title="임원 전용",
        content="<p>기밀</p>",
        content_json={},
        status="PUBLISHED",
        is_active=True,
        min_rank=7,
        allow_groups=[],
        deny_groups=[],
    )
    db_session.add_all([pub_page, exec_page])
    db_session.flush()

    asset_pub = MediaAsset(
        user_id=u7.id,
        app_id="page",
        target_id="public-notice",
        access_level="PROTECTED",
        category="image",
        file_path="PROTECTED/PAGES/public-notice/IMG_1.JPG",
        original_name="a.jpg",
        file_size=100,
        mime_type="image/jpeg",
    )
    asset_exec = MediaAsset(
        user_id=u7.id,
        app_id="page",
        target_id="exec-secret",
        access_level="PROTECTED",
        category="image",
        file_path="PROTECTED/PAGES/exec-secret/IMG_2.JPG",
        original_name="b.jpg",
        file_size=100,
        mime_type="image/jpeg",
    )
    db_session.add_all([asset_pub, asset_exec])
    db_session.commit()

    # 1) min_rank=0 문서에 소속된 PROTECTED 자산: 비로그인(None) 및 Lv.1도 열람 가능
    assert can_user_read_asset(None, asset_pub, db_session) is True
    assert can_user_read_asset(u1, asset_pub, db_session) is True

    # 2) min_rank=7 문서에 소속된 PROTECTED 자산: Lv.2 차단, Lv.7 허용
    assert can_user_read_asset(u2, asset_exec, db_session) is False
    assert can_user_read_asset(u7, asset_exec, db_session) is True


def test_document_media_lifecycle_create_update_delete(db_session):
    from domain.page import page_crud
    from domain.page.page_schema import PageCreate, PageUpdate
    from models import MediaAsset

    u = _create_user(db_session, "doc_owner", rank=9)

    a_keep = MediaAsset(
        user_id=u.id,
        app_id="page",
        target_id=None,
        access_level="PROTECTED",
        category="image",
        file_path="PROTECTED/PAGES/lifecycle-doc/IMG_keep.JPG",
        original_name="keep.jpg",
        file_size=100,
        mime_type="image/jpeg",
    )
    a_remove = MediaAsset(
        user_id=u.id,
        app_id="page",
        target_id=None,
        access_level="PROTECTED",
        category="image",
        file_path="PROTECTED/PAGES/lifecycle-doc/IMG_remove.JPG",
        original_name="remove.jpg",
        file_size=100,
        mime_type="image/jpeg",
    )
    a_private = MediaAsset(
        user_id=u.id,
        app_id="personal_vault",
        target_id=None,
        access_level="PRIVATE",
        category="image",
        file_path="PRIVATE/USERS/1/IMG_priv.JPG",
        original_name="priv.jpg",
        file_size=100,
        mime_type="image/jpeg",
    )
    db_session.add_all([a_keep, a_remove, a_private])
    db_session.commit()

    # 1) 문서 생성: 본문에 포함된 PROTECTED 자산 target_id가 페이지 slug로 바인딩됨
    from datetime import datetime

    pg = page_crud.create_page(
        db_session,
        PageCreate(
            slug="lifecycle-doc",
            title="생명주기 테스트",
            content=f'<img src="/api/media/serve/{a_keep.id}"><img src="/api/media/serve/{a_remove.id}">',
            content_json={},
            status="PUBLISHED",
            min_rank=0,
            published_at=datetime.now(),
        ),
    )
    db_session.refresh(a_keep)
    db_session.refresh(a_remove)
    assert a_keep.target_id == "lifecycle-doc"
    assert a_remove.target_id == "lifecycle-doc"

    # 2) 문서 수정: a_remove를 본문에서 제거 -> a_remove 즉시 격리, a_keep 및 PRIVATE 유지
    page_crud.update_page(
        db_session,
        pg,
        PageUpdate(
            id=pg.id,
            slug="lifecycle-doc",
            title="생명주기 테스트 수정",
            content=f'<img src="/api/media/serve/{a_keep.id}">',
            content_json={},
            status="PUBLISHED",
            min_rank=0,
            published_at=datetime.now(),
        ),
    )
    db_session.refresh(a_keep)
    db_session.refresh(a_remove)
    db_session.refresh(a_private)
    assert a_remove.is_deleted is True
    assert a_keep.is_deleted is False
    assert a_private.is_deleted is False

    # 3) 문서 삭제: 남아 있던 a_keep도 일괄 격리, PRIVATE 원본은 보존
    page_crud.delete_page(db_session, pg)
    db_session.refresh(a_keep)
    db_session.refresh(a_private)
    assert a_keep.is_deleted is True
    assert a_private.is_deleted is False


def test_web_push_enqueues_and_executes_via_system_task_queue(db_session):
    from domain.push import push_service
    from domain.system.task_worker import TASK_HANDLERS
    from models import SystemTask

    assert "WEB_PUSH" in TASK_HANDLERS

    push_service.dispatch_push_async(
        push_service.send_push_to_users,
        user_ids=[10, 20],
        title="배차 확정",
        body="내일 배차가 확정되었습니다.",
        url="/v1/custom/dispatch",
        db=db_session,
    )

    task = db_session.query(SystemTask).filter(SystemTask.task_type == "WEB_PUSH").first()
    assert task is not None
    assert task.status == "PENDING"
    assert task.priority == 2
    assert task.payload["mode"] == "users"
    assert task.payload["user_ids"] == [10, 20]

    res = TASK_HANDLERS["WEB_PUSH"](task, db_session)
    assert res["sent"] == 0
    assert res["failed"] == 0
    assert res["cleaned"] == 0
    assert res["delivery_status"] == "NO_TARGETS"
    assert task.progress_pct == 100


def test_web_push_partial_failure_details_and_resend_failed_only(db_session, monkeypatch):
    from types import SimpleNamespace
    from pywebpush import WebPushException
    from domain.push import push_service
    from domain.push.push_admin_router import list_push_tasks, resend_push_task
    from domain.system.task_worker import TASK_HANDLERS
    from models import PushSubscription, SystemTask, User

    u1 = User(username="push_ok", email="ok@test.local", password="x", real_name="성공사원")
    u2 = User(username="push_fail", email="fail@test.local", password="x", real_name="실패사원")
    u3 = User(username="push_gone", email="gone@test.local", password="x", real_name="만료사원")
    db_session.add_all([u1, u2, u3])
    db_session.flush()

    s_ok = PushSubscription(user_id=u1.id, endpoint="https://push.local/ok", p256dh="k1", auth="a1")
    s_fail = PushSubscription(user_id=u2.id, endpoint="https://push.local/fail", p256dh="k2", auth="a2")
    s_gone = PushSubscription(user_id=u3.id, endpoint="https://push.local/gone", p256dh="k3", auth="a3")
    db_session.add_all([s_ok, s_fail, s_gone])
    db_session.commit()

    def fake_webpush(subscription_info, **kwargs):
        ep = subscription_info["endpoint"]
        if ep.endswith("/fail"):
            err = WebPushException("VAPID 403 forbidden")
            err.response = SimpleNamespace(status_code=403)
            raise err
        if ep.endswith("/gone"):
            err = WebPushException("Gone 410")
            err.response = SimpleNamespace(status_code=410)
            raise err
        return True

    monkeypatch.setattr(push_service, "webpush", fake_webpush)

    tid = push_service.enqueue_web_push(
        mode="all",
        payload={"title": "공지", "body": "테스트 본문", "url": "/"},
        db=db_session,
        priority=1,
    )
    task = db_session.query(SystemTask).filter(SystemTask.id == tid).first()
    res = TASK_HANDLERS["WEB_PUSH"](task, db_session)
    task.status = "SUCCESS"
    task.result = res
    db_session.commit()

    assert res["total"] == 3
    assert res["sent"] == 1
    assert res["failed"] == 2
    assert res["cleaned"] == 1
    assert res["delivery_status"] == "PARTIAL_FAILED"
    assert res["failed_sub_ids"] == [s_fail.id]
    assert res["status_summary"] == {"403": 1, "410": 1}

    # list_push_tasks 검증
    listing = list_push_tasks(delivery_filter="partial_failed", limit=20, db=db_session, admin=u1)
    assert listing["summary"]["partial_failed_count"] >= 1
    assert len(listing["items"]) == 1
    item = listing["items"][0]
    assert item["delivery_status"] == "PARTIAL_FAILED"
    assert item["result"]["retryable_failed_count"] == 1
    assert len(item["result"]["failed_details"]) == 2

    # 실패 기기만 재발송 검증
    resend_res = resend_push_task(task_id=tid, body={"scope": "failed_only"}, db=db_session, admin=u1)
    assert resend_res["queued"] is True
    assert resend_res["scope"] == "failed_only"
    assert resend_res["target_count"] == 1

    retry_task = db_session.query(SystemTask).filter(SystemTask.id == resend_res["task_id"]).first()
    assert retry_task.payload["mode"] == "subscriptions"
    assert retry_task.payload["subscription_ids"] == [s_fail.id]
    assert retry_task.payload["retry_of_task_id"] == tid
