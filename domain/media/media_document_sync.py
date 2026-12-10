import re
from typing import Dict, List, Optional
from sqlalchemy.orm import Session

from domain.media import media_config as config
from models import MediaAsset

_SERVE_ID_RE = re.compile(r"/media/serve/(\d+)")


def extract_media_asset_ids_from_html(content: Optional[str]) -> set[int]:
    """본문 HTML(이미지·슬라이더 data-images·PDF/동영상 링크 포함)에서 /media/serve/{id} 자산 ID를 추출합니다."""
    if not content:
        return set()
    return {int(m) for m in _SERVE_ID_RE.findall(content)}


def sync_document_media_on_save(
    db: Session,
    app_id: str,
    primary_target_id: str,
    new_content: Optional[str],
    old_content: Optional[str] = None,
    extra_target_ids: Optional[List[str]] = None,
) -> int:
    """
    [문서 생성·수정 저장 시 미디어 생명주기 동기화]
    1. 본문에 남아 있는 해당 앱 소속 PROTECTED/PUBLIC 자산의 target_id를 문서 식별자로 바인딩합니다.
    2. 수정 저장(old_content 전달) 시 이전 본문에서 제거되었거나 해당 문서에 묶여 있으나
       새 본문에서 빠진 PROTECTED/PUBLIC 자산 레코드 및 파일을 즉시 격리(delete_asset)합니다.
    ※ PRIVATE(개인 보관함) 및 SYSTEM 자산은 절대 건드리지 않습니다.
    """
    from domain.media.media_service import delete_asset

    new_ids = extract_media_asset_ids_from_html(new_content)
    doc_tiers = (config.MEDIA_TIERS["PROTECTED"], config.MEDIA_TIERS["PUBLIC"])

    if new_ids and primary_target_id:
        db.query(MediaAsset).filter(
            MediaAsset.id.in_(new_ids),
            MediaAsset.app_id == app_id,
            MediaAsset.access_level.in_(doc_tiers),
            MediaAsset.is_deleted == False,
        ).update({"target_id": str(primary_target_id)}, synchronize_session=False)

    if old_content is None:
        return 0

    target_id_set = {str(primary_target_id)} if primary_target_id else set()
    for tid in extra_target_ids or []:
        if tid:
            target_id_set.add(str(tid))

    old_ids = extract_media_asset_ids_from_html(old_content)
    removed_ids = old_ids - new_ids

    candidates: Dict[int, MediaAsset] = {}
    if target_id_set:
        for asset in (
            db.query(MediaAsset)
            .filter(
                MediaAsset.app_id == app_id,
                MediaAsset.target_id.in_(target_id_set),
                MediaAsset.access_level.in_(doc_tiers),
                MediaAsset.is_deleted == False,
            )
            .all()
        ):
            if asset.id not in new_ids:
                candidates[asset.id] = asset

    if removed_ids:
        for asset in (
            db.query(MediaAsset)
            .filter(
                MediaAsset.id.in_(removed_ids),
                MediaAsset.app_id == app_id,
                MediaAsset.access_level.in_(doc_tiers),
                MediaAsset.is_deleted == False,
            )
            .all()
        ):
            candidates[asset.id] = asset

    cleaned = 0
    for asset_id in candidates:
        if delete_asset(db, asset_id):
            cleaned += 1
    return cleaned


def delete_document_media(
    db: Session,
    app_id: str,
    target_ids: List[str],
    content: Optional[str] = None,
) -> int:
    """
    [문서 삭제 시 소속 미디어 레코드·파일 일괄 정리]
    - 해당 문서(target_ids)에 소속되었거나 본문에 참조된 동일 app_id의 PROTECTED/PUBLIC 자산을 일괄 격리합니다.
    - PRIVATE(개인 보관함) 및 SYSTEM 자산은 보존합니다.
    """
    from domain.media.media_service import delete_asset

    doc_tiers = (config.MEDIA_TIERS["PROTECTED"], config.MEDIA_TIERS["PUBLIC"])
    clean_targets = {str(t) for t in target_ids if t}
    content_ids = extract_media_asset_ids_from_html(content)

    candidates: Dict[int, MediaAsset] = {}
    if clean_targets:
        for asset in (
            db.query(MediaAsset)
            .filter(
                MediaAsset.app_id == app_id,
                MediaAsset.target_id.in_(clean_targets),
                MediaAsset.access_level.in_(doc_tiers),
                MediaAsset.is_deleted == False,
            )
            .all()
        ):
            candidates[asset.id] = asset

    if content_ids:
        for asset in (
            db.query(MediaAsset)
            .filter(
                MediaAsset.id.in_(content_ids),
                MediaAsset.app_id == app_id,
                MediaAsset.access_level.in_(doc_tiers),
                MediaAsset.is_deleted == False,
            )
            .all()
        ):
            candidates[asset.id] = asset

    cleaned = 0
    for asset_id in candidates:
        if delete_asset(db, asset_id):
            cleaned += 1
    return cleaned
