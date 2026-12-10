import os
import posixpath
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from domain.media import media_config as config
from domain.media.media_policy_service import check_is_media_admin, get_media_settings
from models import User

TEXT_UTF8_NORMALIZE_EXTENSIONS = {".txt", ".csv", ".md", ".log"}


def safe_makedirs(path: str, mode: int = 0o775) -> None:
    """모든 계층의 폴더 권한을 보장하며 디렉터리를 생성합니다."""
    if not os.path.exists(path):
        os.makedirs(path, mode=mode, exist_ok=True)
        curr = path
        root_path = os.path.abspath(config.MEDIA_ROOT)
        while curr:
            abs_curr = os.path.abspath(curr)
            if len(abs_curr) <= len(root_path):
                break
            try:
                os.chmod(abs_curr, mode)
            except Exception:
                break
            curr = os.path.dirname(curr)


def media_get_access_level(user: User, app_id: str, db: Optional[Session] = None) -> str:
    """명시적 access_level 미전달 시 동적 설정(default_upload_tier_for_user)을 반환합니다."""
    if db is not None:
        settings = get_media_settings(db)
        if check_is_media_admin(user, db, action="write"):
            return "PUBLIC"
        return str(settings.get("default_upload_tier_for_user", "PUBLIC")).upper()
    return "PUBLIC"


def normalize_text_bytes_to_utf8(content: bytes, file_ext_lower: str) -> bytes:
    """
    Windows ANSI(CP949/EUC-KR)로 저장된 텍스트(.txt/.csv/.md/.log) 업로드 시
    UTF-8로 정규화하여 브라우저/PWA 미리보기 및 다운로드 시 한글 깨짐을 방지합니다.
    """
    if file_ext_lower not in TEXT_UTF8_NORMALIZE_EXTENSIONS or not content:
        return content
    try:
        content.decode("utf-8")
        return content
    except UnicodeDecodeError:
        try:
            return content.decode("cp949").encode("utf-8")
        except UnicodeDecodeError:
            return content


def classify_media_category(mime_type: str, file_ext_lower: str) -> str:
    if (mime_type or "").startswith("image/"):
        return config.MEDIA_CATEGORIES["IMAGE"]
    if (mime_type or "").startswith("video/") or file_ext_lower in config.VIDEO_EXTENSIONS:
        return config.MEDIA_CATEGORIES["VIDEO"]
    if file_ext_lower in config.ARCHIVE_EXTENSIONS:
        return config.MEDIA_CATEGORIES["ARCHIVE"]
    return config.MEDIA_CATEGORIES["DOCUMENT"]


def media_generate_path(access_level: str, category: str, user_id: int) -> str:
    now = datetime.now()
    date_path = now.strftime("%Y/%m/%d")
    tier_folder = config.MEDIA_TIERS.get(access_level.upper(), "PUBLIC")
    category_folder = category.upper()

    if access_level.upper() == "PRIVATE":
        return os.path.join(tier_folder, "USERS", str(user_id), category_folder, date_path)
    return os.path.join(tier_folder, category_folder, date_path)


def sanitize_sub_path(tier_folder: str, sub_path: str) -> str:
    """sub_path의 ../ 경로 이탈을 차단하고 tier_folder 기준 안전한 상대 경로를 반환합니다."""
    raw = (sub_path or "").replace("\\", "/").strip("/")
    if not raw:
        return tier_folder
    norm = posixpath.normpath(raw)
    if norm in (".", "..") or norm.startswith("../"):
        raise HTTPException(status_code=400, detail="유효하지 않은 저장 경로입니다 (Path traversal blocked).")
    candidate_rel = os.path.join(tier_folder, norm).replace("\\", "/")
    real_tier_root = os.path.realpath(os.path.join(config.MEDIA_ROOT, tier_folder))
    real_target = os.path.realpath(os.path.join(config.MEDIA_ROOT, candidate_rel))
    if not (real_target == real_tier_root or real_target.startswith(real_tier_root + os.sep)):
        raise HTTPException(status_code=400, detail="유효하지 않은 저장 경로입니다 (Path traversal blocked).")
    return candidate_rel


def sanitize_original_filename(original_name: str) -> str:
    """업로드 원본 파일명에서 경로 구분자(/, \\) 및 상위 이동(..)을 제거합니다."""
    base = os.path.basename((original_name or "unnamed").replace("\\", "/")).strip()
    if not base or base in (".", ".."):
        return "unnamed"
    return base


def get_unique_filename(directory: str, filename: str) -> str:
    name, ext = os.path.splitext(filename)
    counter = 1
    new_filename = filename
    while os.path.exists(os.path.join(directory, new_filename)):
        new_filename = f"{name}_{counter}{ext}"
        counter += 1
    return new_filename
