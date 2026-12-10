import csv
import io
import os
import zipfile
from typing import Any, Dict, List, Optional
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from domain.v1.board.board_permissions import (
    is_board_pin_enabled,
    is_post_effectively_pinned,
    mask_post_author_name,
)
from models import BoardConfig, MediaAsset, Post, User


def bulk_operate_posts(
    db: Session,
    board: BoardConfig,
    post_ids: List[int],
    action: str,
    target_board_slug: Optional[str] = None,
) -> Dict[str, Any]:
    """게시판 관리자 일괄 작업 (delete / pin / unpin / move)"""
    from domain.v1.board.board_crud import _allocate_next_board_seq, delete_post, get_board_by_slug

    clean_ids = [int(pid) for pid in post_ids if isinstance(pid, int) or str(pid).isdigit()]
    if not clean_ids:
        return {"affected": 0, "action": action}

    posts = (
        db.query(Post)
        .filter(
            Post.board_id == board.id,
            Post.id.in_(clean_ids),
            Post.is_deleted == False,
        )
        .all()
    )
    if not posts:
        return {"affected": 0, "action": action}

    if action == "delete":
        for p in posts:
            delete_post(db, p)
        return {"affected": len(posts), "action": "delete"}

    if action in ("pin", "unpin"):
        pinned_val = action == "pin"
        for p in posts:
            extra = dict(p.extra_data or {})
            extra["is_pinned"] = pinned_val
            p.extra_data = extra
        db.commit()
        return {"affected": len(posts), "action": action}

    if action == "move":
        if not target_board_slug:
            raise ValueError("이동할 대상 게시판 슬러그를 선택해 주세요.")
        target_board = get_board_by_slug(db, target_board_slug)
        if not target_board:
            raise ValueError("이동 대상 게시판을 찾을 수 없습니다.")
        if target_board.id == board.id:
            raise ValueError("현재 게시판과 동일한 게시판으로는 이동할 수 없습니다.")
        for p in posts:
            p.board_id = target_board.id
            p.board_seq = _allocate_next_board_seq(db, target_board.id)
        db.commit()
        return {
            "affected": len(posts),
            "action": "move",
            "target_board_slug": target_board.slug,
            "target_board_name": target_board.name,
        }

    raise ValueError(f"지원하지 않는 일괄 작업입니다: {action}")


def export_posts_csv(
    db: Session,
    board: BoardConfig,
    current_user: Optional[User],
    keyword: str = "",
    category: Optional[str] = None,
) -> bytes:
    """게시판 목록 UTF-8 BOM CSV 내보내기 (Excel 한글 호환)"""
    from domain.v1.board.board_crud import get_post_list

    _, posts = get_post_list(
        db,
        board_id=board.id,
        skip=0,
        limit=2000,
        user=current_user,
        keyword=keyword,
        board=board,
        category=category or "",
        use_pin=is_board_pin_enabled(board.options),
    )

    custom_fields: List[tuple[str, str]] = []
    raw_fields_def = board.fields_def if isinstance(board.fields_def, list) else []
    for fdef in raw_fields_def:
        if not isinstance(fdef, dict):
            continue
        fkey = str(fdef.get("key") or "").strip()
        if not fkey:
            continue
        flabel = str(fdef.get("label") or fkey).strip()
        custom_fields.append((fkey, flabel))

    def _fmt_custom_val(val: Any) -> str:
        if val is None:
            return ""
        if isinstance(val, bool):
            return "Y" if val else "N"
        if isinstance(val, list):
            return ", ".join(str(v) for v in val)
        return str(val)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["번호", "카테고리", "제목", "작성자", "고정공지", "조회수", "작성일", "상태"]
        + [flabel for _, flabel in custom_fields]
    )
    for p in posts:
        if isinstance(p, dict):
            extra = p.get("extra_data") if isinstance(p.get("extra_data"), dict) else {}
            create_dt = p.get("create_date")
            dt_str = create_dt.strftime("%Y-%m-%d %H:%M") if hasattr(create_dt, "strftime") else str(create_dt or "")
            writer.writerow(
                [
                    p.get("board_seq") or p.get("id"),
                    extra.get("category") or "",
                    p.get("title") or "",
                    p.get("user_name") or "",
                    "Y" if (p.get("is_pinned") or extra.get("is_pinned")) else "N",
                    p.get("view_count") or 0,
                    dt_str,
                    p.get("status") or "published",
                ]
                + [_fmt_custom_val(extra.get(fkey)) for fkey, _ in custom_fields]
            )
        else:
            extra = p.extra_data if isinstance(p.extra_data, dict) else {}
            writer.writerow(
                [
                    p.board_seq or p.id,
                    extra.get("category") or "",
                    p.title or "",
                    getattr(p, "user_name", None) or mask_post_author_name(p, current_user, board, db=db),
                    "Y" if is_post_effectively_pinned(p) else "N",
                    p.view_count or 0,
                    p.create_date.strftime("%Y-%m-%d %H:%M") if p.create_date else "",
                    p.status or "published",
                ]
                + [_fmt_custom_val(extra.get(fkey)) for fkey, _ in custom_fields]
            )

    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def build_post_attachments_zip(db: Session, post: Post) -> tuple[bytes, int]:
    """게시글 소속 첨부 미디어 파일 전체를 ZIP으로 일괄 패키징"""
    from domain.media import media_service

    html_ids = media_service.extract_media_asset_ids_from_html(post.content)
    assets = (
        db.query(MediaAsset)
        .filter(
            MediaAsset.is_deleted == False,
            or_(
                and_(MediaAsset.app_id == "board", MediaAsset.target_id == str(post.id)),
                MediaAsset.id.in_(html_ids) if html_ids else False,
            ),
        )
        .all()
    )
    buf = io.BytesIO()
    count = 0
    used_names: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for asset in assets:
            file_path = getattr(asset, "file_path", None) or getattr(asset, "storage_path", None)
            if not file_path or not os.path.isfile(file_path):
                continue
            base_name = getattr(asset, "original_name", None) or os.path.basename(file_path) or f"file_{asset.id}"
            arc_name = base_name
            idx = 2
            while arc_name in used_names:
                stem, ext = os.path.splitext(base_name)
                arc_name = f"{stem}_{idx}{ext}"
                idx += 1
            used_names.add(arc_name)
            zf.write(file_path, arcname=arc_name)
            count += 1
    return buf.getvalue(), count
