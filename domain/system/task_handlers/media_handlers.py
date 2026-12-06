"""
============================================================================
[미디어 도메인 비동기 태스크 핸들러 (domain/system/task_handlers/media_handlers.py)]
============================================================================
- MEDIA_ISOLATE, THUMB_GEN, MEDIA_BACKUP, MEDIA_GC 핸들러를 전담합니다.
"""

from datetime import datetime
import logging
import os
import shutil
import uuid

from PIL import Image
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from domain.media import media_config as config
from domain.media import media_service
from domain.system.task_service import enqueue_task
from models import MediaAsset, SystemTask

logger = logging.getLogger("task_worker.media")


def register_media_handlers(register_handler) -> None:
    @register_handler("MEDIA_ISOLATE")
    def handle_media_isolate(task: SystemTask, db: Session):
        """미디어 격리 처리기 (.DEL_{YYYYMMDD}_{기존파일명})"""
        file_path = task.payload.get("file_path")
        asset_id = task.payload.get("asset_id")
        if not file_path:
            raise FileNotFoundError("file_path가 비어 있습니다.")

        today_str = datetime.now().strftime("%Y%m%d")
        dir_name = os.path.dirname(file_path)
        base_name = os.path.basename(file_path)
        isolated_count = 0

        if os.path.exists(file_path):
            if not base_name.startswith(config.PREFIX["DELETE"]):
                new_name = f"{config.PREFIX['DELETE']}{today_str}_{base_name}"
                os.rename(file_path, os.path.join(dir_name, new_name))
                isolated_count += 1
                logger.info(f"🛡️ 원본 격리 완료: {new_name}")

        thumb_dir = os.path.join(dir_name, config.THUMB_FOLDER_NAME)
        if os.path.exists(thumb_dir):
            uuid_key = os.path.splitext(base_name)[0]
            if uuid_key.startswith(config.PREFIX["IMAGE"]):
                uuid_key = uuid_key[len(config.PREFIX["IMAGE"]):]
            for t_file in os.listdir(thumb_dir):
                if uuid_key and uuid_key in t_file and not t_file.startswith(config.PREFIX["DELETE"]):
                    os.rename(
                        os.path.join(thumb_dir, t_file),
                        os.path.join(thumb_dir, f"{config.PREFIX['DELETE']}{today_str}_{t_file}"),
                    )
                    isolated_count += 1
            if isolated_count > 0:
                logger.info(f"🛡️ 썸네일 세트 격리 완료 (asset_id={asset_id})")

        task.progress_pct = 100
        return {
            "status": "isolated" if isolated_count > 0 else "already_absent",
            "isolated_count": isolated_count,
            "date": today_str,
        }

    @register_handler("THUMB_GEN")
    def handle_thumb_gen(task: SystemTask, db: Session):
        """고해상도 썸네일(SM/MD/LG) 비동기 생성 핸들러"""
        asset_id = task.payload.get("asset_id")
        asset = db.query(MediaAsset).filter(MediaAsset.id == asset_id).first()
        if not asset:
            logger.warning(f"⚠️ [THUMB_GEN] 자산 부재로 작업 취소: asset_id={asset_id}")
            task.status = "CANCELLED"
            task.progress_pct = 100
            return {"status": "cancelled", "reason": f"자산을 찾을 수 없습니다: {asset_id}"}

        abs_file_path = os.path.join(config.MEDIA_ROOT, asset.file_path)
        if not os.path.exists(abs_file_path):
            logger.warning(f"⚠️ [THUMB_GEN] 원본 파일 부재로 작업 취소: {abs_file_path}")
            task.status = "CANCELLED"
            task.progress_pct = 100
            return {"status": "cancelled", "reason": f"원본 파일을 찾을 수 없습니다: {abs_file_path}"}

        from domain.media.media_explorer_service import extract_asset_uuid
        from domain.media.media_policy_service import get_media_settings, get_thumb_specs_from_settings

        settings = get_media_settings(db)
        thumb_specs = get_thumb_specs_from_settings(settings)
        webp_quality = int(settings.get("webp_quality", config.WEBP_QUALITY))

        with Image.open(abs_file_path) as img:
            meta_info = asset.meta_info or {}
            if "thumbs" not in meta_info:
                meta_info["thumbs"] = {}

            dir_name = os.path.dirname(abs_file_path)
            thumb_dir = os.path.join(dir_name, config.THUMB_FOLDER_NAME)
            media_service.safe_makedirs(thumb_dir)

            unique_id = extract_asset_uuid(asset.file_path)
            if img.mode in ("P", "CMYK"):
                img = img.convert("RGB")

            for key in ("SM", "MD", "LG"):
                cfg = thumb_specs[key]
                t_img = img.copy()
                t_img.thumbnail(cfg["size"], Image.Resampling.LANCZOS)

                t_filename = f"{config.PREFIX['THUMB']}{unique_id}_{cfg['suffix']}.WEBP"
                t_abs_path = os.path.join(thumb_dir, t_filename)
                t_rel_path = os.path.join(
                    os.path.dirname(asset.file_path), config.THUMB_FOLDER_NAME, t_filename
                ).replace("\\", "/")

                t_img.save(t_abs_path, "WEBP", quality=webp_quality)
                os.chmod(t_abs_path, 0o644)
                meta_info["thumbs"][key.lower()] = t_rel_path
                if key == "SM":
                    asset.thumbnail_path = t_rel_path

            asset.meta_info = meta_info
            flag_modified(asset, "meta_info")
            db.commit()

        task.progress_pct = 100
        logger.info(f"🎨 고해상도 썸네일 생성 완료: {asset.id}")
        return {"status": "success", "asset_id": asset_id}

    @register_handler("MEDIA_BACKUP")
    def handle_media_backup(task: SystemTask, db: Session):
        """미디어 비동기 백업 핸들러 (PRIVATE 계층 복사 + DB 레코드 생성)"""
        asset_ids = task.payload.get("asset_ids", [])
        user_id = task.payload.get("target_user_id")

        today_str = datetime.now().strftime("%Y-%m-%d")
        backup_sub_path = f"USERS/{user_id}/ADMIN_BACKUPS/{today_str}"
        backup_root = os.path.join(config.MEDIA_ROOT, "PRIVATE", backup_sub_path)

        success_count = 0
        errors = []

        from domain.media.media_explorer_service import resolve_best_fallback_abs

        assets = db.query(MediaAsset).filter(MediaAsset.id.in_(asset_ids)).all()
        for asset in assets:
            try:
                src_path, resolved_display, used_fallback_thumb = resolve_best_fallback_abs(asset)
                if not src_path:
                    errors.append(f"Source not found: {asset.original_name}")
                    continue

                category_dir = "IMAGE" if asset.category == "image" else "DOCUMENT"
                target_dir = os.path.join(backup_root, category_dir)
                media_service.safe_makedirs(target_dir)

                backup_uuid = str(uuid.uuid4())
                if asset.category == "image":
                    ext = ".WEBP" if used_fallback_thumb else (os.path.splitext(src_path)[1].upper() or ".JPG")
                    dst_filename = f"{config.PREFIX['IMAGE']}{backup_uuid}{ext}"
                    orig_display = resolved_display
                else:
                    orig_stem, orig_ext = os.path.splitext(asset.original_name)
                    ext = (orig_ext or os.path.splitext(src_path)[1]).upper()
                    dst_filename = f"{config.PREFIX['DOC']}{backup_uuid[:8]}_{orig_stem or 'backup'}{ext}"
                    orig_display = asset.original_name

                dst_path = os.path.join(target_dir, dst_filename)
                shutil.copy2(src_path, dst_path)
                os.chmod(dst_path, 0o644)

                new_asset = MediaAsset(
                    user_id=user_id,
                    access_level="PRIVATE",
                    app_id="admin_backup",
                    target_id=today_str,
                    original_name=orig_display,
                    file_path=os.path.join("PRIVATE", backup_sub_path, category_dir, dst_filename).replace("\\", "/"),
                    file_size=os.path.getsize(dst_path),
                    mime_type="image/webp" if used_fallback_thumb else asset.mime_type,
                    category=asset.category,
                    meta_info={
                        "original_name": orig_display,
                        "backed_up_from": asset.id,
                        "has_original": True,
                    },
                )
                db.add(new_asset)
                db.flush()

                if asset.category == "image":
                    enqueue_task(
                        db=db,
                        task_type="THUMB_GEN",
                        payload={"asset_id": new_asset.id},
                        unique_key=f"thumb-gen-{new_asset.id}",
                        priority=7,
                    )

                success_count += 1
            except Exception as e:
                errors.append(f"Backup failed for {asset.id}: {str(e)}")

        db.commit()
        logger.info(f"💾 백업 완료 (ID: {task.id}): {success_count}개 성공, {len(errors)}개 실패")
        return {"status": "finished", "success_count": success_count, "errors": errors}

    @register_handler("MEDIA_GC")
    def handle_media_gc(task: SystemTask, db: Session):
        """미디어 스토리지 가비지 컬렉션(GC) 핸들러"""
        from domain.media.media_gc_service import MediaGCService

        service = MediaGCService(db)
        task_indices = task.payload.get("indices") or service.settings.get("default_gc_indices", [1, 2, 3, 4, 5, 6])
        logger.info(f"🧹 시스템 정리를 시작합니다 (작업: {task_indices})")
        results = service.run_tasks(task_indices)
        return {"status": "finished", "results": results}
