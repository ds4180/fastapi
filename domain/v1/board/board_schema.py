from pydantic import BaseModel, ConfigDict
from typing import List, Optional, Any, Dict
from datetime import datetime

class BoardConfigSchema(BaseModel):
    id: int
    slug: str
    name: str
    description: Optional[str] = None
    layout_type: str
    items_per_page: int
    service_instance_id: Optional[int] = None
    service_app_ids: List[Any] = []
    fields_def: List[Any]
    options: Dict[str, Any]
    min_read_rank: int = 0
    min_write_rank: int = 2
    allow_groups: Any = []
    deny_groups: Any = []
    perm_read: Dict[str, Any]
    perm_write: Dict[str, Any]
    is_active: bool
    create_date: datetime

    model_config = ConfigDict(from_attributes=True)

class PostSimpleSchema(BaseModel):
    id: int
    board_seq: Optional[int] = None
    title: str
    content: Optional[str] = None # HTML 본문 추가
    content_json: Optional[Any] = None
    extra_data: Dict[str, Any] = {} # 커스텀 필드 데이터
    status: str
    view_count: int
    create_date: datetime
    user_name: Optional[str] = None
    is_read: bool = False
    like_count: int = 0
    comment_count: int = 0

    model_config = ConfigDict(from_attributes=True)

# --- Post CRUD Schemas ---

class PostCreate(BaseModel):
    title: str
    content: Optional[str] = None
    content_json: Optional[Any] = None
    extra_data: Dict[str, Any] = {}
    status: str = "published"
    media_ids: List[int] = [] # ⚠️ 업로드된 미디어 자산 ID 목록

class PostUpdate(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    content_json: Optional[Any] = None
    extra_data: Optional[Dict[str, Any]] = None
    status: Optional[str] = None
    media_ids: Optional[List[int]] = None # ⚠️ 수정 시 추가/변경된 미디어 ID 목록

class PostListSchema(BaseModel):
    total: int = 0
    posts: List[PostSimpleSchema] = []
    board: BoardConfigSchema

class LandingPageResponse(BaseModel):
    config: Optional[BoardConfigSchema] = None
    post: Optional[PostSimpleSchema] = None
    message: str = "success"

# --- Post Detail Response with Bindings ---

class ServiceBindingSchema(BaseModel):
    service_id: str
    engine_id: str
    service_component: str
    config: Dict[str, Any]
    permissions: Optional[Dict[str, Any]] = None

class PostDetailResponse(BaseModel):
    post: PostSimpleSchema
    board: BoardConfigSchema
    bindings: List[ServiceBindingSchema] = []
