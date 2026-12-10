"""
============================================================================
[미디어 보안 서빙·썸네일 탐색·경로 검증 헬퍼 (domain/media/media_serve_resolver.py)]
============================================================================
"""

from __future__ import annotations

import os
from typing import Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from domain.media import media_config as config
from domain.system.task_service import enqueue_task
from models import MediaAsset

TIER_INTERNAL_MAP = {
    "PROTECTED": "/PROTECTED/",
    "PRIVATE": "/PRIVATE/",
    "SYSTEM": "/SYSTEM/",
}

EXT_CONTENT_TYPES = {
    "webp": "image/webp",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "svg": "image/svg+xml",
    "pdf": "application/pdf",
    "txt": "text/plain; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "log": "text/plain; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "m4v": "video/mp4",
    "ogg": "video/ogg",
    "zip": "application/zip",
}


def validate_safe_path(target_dir: str) -> None:
    """Path Traversal(../)을 통한 MEDIA_ROOT 외부 경로 이탈 원천 차단"""
    real_root = os.path.realpath(config.MEDIA_ROOT)
    real_target = os.path.realpath(target_dir)
    if not (real_target == real_root or real_target.startswith(real_root + os.sep)):
        raise HTTPException(status_code=400, detail="유효하지 않은 경로입니다 (Path traversal blocked).")


def extract_asset_uuid(file_path: str) -> str:
    """IMG_{uuid}.{EXT} 또는 일반 파일 경로에서 기준 식별자를 안전하게 추출합니다."""
    base_name = os.path.basename(file_path or "")
    stem = os.path.splitext(base_name)[0]
    if stem.startswith(config.PREFIX["IMAGE"]):
        return stem[len(config.PREFIX["IMAGE"]):]
    return stem


def resolve_existing_thumb_rel(asset: MediaAsset, size_key: str) -> Optional[str]:
    """
    요청한 해상도(SM / MD / LG)의 썸네일이 디스크에 실제 존재하는지
    표준 경로 -> meta_info 기록 -> 레거시 thumbnails 폴더 순으로 탐색해 상대 경로를 반환합니다.
    """
    size_upper = size_key.upper()
    size_lower = size_key.lower()
    dir_name = os.path.dirname(asset.file_path or "")
    unique_id = extract_asset_uuid(asset.file_path or "")

    std_name = f"{config.PREFIX['THUMB']}{unique_id}_{size_upper}.WEBP"
    std_rel = os.path.join(dir_name, config.THUMB_FOLDER_NAME, std_name).replace("\\", "/")
    if os.path.exists(os.path.join(config.MEDIA_ROOT, std_rel)):
        return std_rel

    meta_thumbs = (asset.meta_info or {}).get("thumbs")
    if isinstance(meta_thumbs, dict):
        saved_rel = meta_thumbs.get(size_lower) or meta_thumbs.get(size_upper)
        if saved_rel and os.path.exists(os.path.join(config.MEDIA_ROOT, saved_rel)):
            return saved_rel.replace("\\", "/")

    legacy_name = f"{unique_id}_{size_lower}.webp"
    legacy_rel = os.path.join(dir_name, config.LEGACY_THUMB_FOLDER_NAME, legacy_name).replace("\\", "/")
    if os.path.exists(os.path.join(config.MEDIA_ROOT, legacy_rel)):
        return legacy_rel

    return None


def resolve_best_fallback_abs(asset: MediaAsset) -> Tuple[Optional[str], str, bool]:
    """
    다운로드·백업·ZIP 압축 시 원본 파일이 존재하면 원본을,
    원본 부재(배포 복제본·60일 만료) 이미지라면 최고화질 썸네일(LG -> MD -> SM)을 반환합니다.
    """
    orig_abs = os.path.join(config.MEDIA_ROOT, asset.file_path)
    if os.path.exists(orig_abs):
        return orig_abs, asset.original_name, False

    if asset.category == config.MEDIA_CATEGORIES["IMAGE"]:
        for sz in ("LG", "MD", "SM"):
            thumb_rel = resolve_existing_thumb_rel(asset, sz)
            if thumb_rel:
                stem = os.path.splitext(asset.original_name or "")[0] or f"asset_{asset.id}"
                return os.path.join(config.MEDIA_ROOT, thumb_rel), f"{stem}.webp", True

    return None, asset.original_name, False


def guess_content_type(rel_path: str, fallback_mime: Optional[str] = None) -> str:
    ext = (rel_path.rsplit(".", 1)[-1] if "." in rel_path else "").lower()
    mime = EXT_CONTENT_TYPES.get(ext) or fallback_mime or "application/octet-stream"
    if mime.lower().startswith("text/") and "charset=" not in mime.lower():
        return f"{mime}; charset=utf-8"
    return mime


def resolve_secure_serve_response(
    db: Session,
    asset: MediaAsset,
    size: Optional[str] = None,
) -> Tuple[Optional[str], str]:
    """보안 서빙(/media/serve/{id}) 대상의 Nginx X-Accel-Redirect 경로와 Content-Type을 계산합니다."""
    target_rel_path = asset.file_path
    orig_abs_path = os.path.join(config.MEDIA_ROOT, asset.file_path)

    if not size and asset.category == config.MEDIA_CATEGORIES["IMAGE"]:
        has_no_orig = (asset.meta_info or {}).get("has_original") is False or not os.path.exists(orig_abs_path)
        if has_no_orig:
            fallback_rel = None
            for sz in ("LG", "MD", "SM"):
                fallback_rel = resolve_existing_thumb_rel(asset, sz)
                if fallback_rel:
                    break
            if not fallback_rel:
                return None, ""
            target_rel_path = fallback_rel

    elif size and size.upper() in ("SM", "MD", "LG"):
        found_rel = resolve_existing_thumb_rel(asset, size.upper())
        if found_rel:
            target_rel_path = found_rel
        else:
            if asset.is_deleted or not os.path.exists(orig_abs_path):
                return None, ""
            enqueue_task(db, "THUMB_GEN", {"asset_id": asset.id}, priority=2, unique_key=f"thumb-gen-{asset.id}")
            db.commit()
            return None, ""

    internal_prefix = TIER_INTERNAL_MAP.get(asset.access_level, "/PUBLIC/")
    parts = target_rel_path.split("/")
    path_without_tier = "/".join(parts[1:]) if parts and parts[0].upper() in config.MEDIA_TIERS else target_rel_path
    redirect_path = f"{internal_prefix}{path_without_tier}"
    content_type = guess_content_type(target_rel_path, asset.mime_type)
    return redirect_path, content_type


def is_protected_root_folder(upper_tier: str, clean_fpath: str) -> bool:
    """일괄 삭제(bulk-delete) 시 리네임 격리로부터 보호해야 하는 시스템 기준 루트 경로 판별"""
    if not clean_fpath:
        return True
    upper_path = clean_fpath.upper()
    if upper_tier == "SYSTEM" and upper_path in ("GLOBAL", "GLOBAL/OFFICE"):
        return True
    if upper_tier == "PRIVATE":
        parts = [p for p in upper_path.split("/") if p]
        if parts == ["USERS"] or (len(parts) == 2 and parts[0] == "USERS"):
            return True
    return False


def validate_folder_creation_name(folder_name: str, clean_sub_path: str) -> str:
    """폴더 생성 이름의 경로 문자·숨김 접두어·시스템 예약어 충돌 여부를 검증하고 정규화된 이름을 반환합니다."""
    clean_name = (folder_name or "").strip().strip("/")
    if not clean_name or "/" in clean_name or "\\" in clean_name or clean_name in (".", ".."):
        raise HTTPException(status_code=400, detail="유효하지 않은 폴더 이름입니다.")

    upper_name = clean_name.upper()
    if clean_name.startswith(".") or upper_name.startswith("DEL_"):
        raise HTTPException(
            status_code=400,
            detail="점(.) 또는 시스템 격리 예약어(DEL_)로 시작하는 폴더 이름은 사용할 수 없습니다.",
        )
    if upper_name in config.RESERVED_FOLDER_NAMES:
        raise HTTPException(
            status_code=400,
            detail=f"'{clean_name}'은(는) 시스템 예약 폴더명이므로 사용할 수 없습니다.",
        )
    if not clean_sub_path and upper_name in config.RESERVED_ROOT_SUBFOLDERS:
        raise HTTPException(
            status_code=400,
            detail=f"최상위 경로에서는 시스템 구조 예약 폴더('{clean_name}')를 수동 생성할 수 없습니다.",
        )
    return clean_name
