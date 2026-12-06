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
