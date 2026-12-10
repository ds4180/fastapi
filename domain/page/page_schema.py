from pydantic import BaseModel, ConfigDict, field_validator
from datetime import datetime
from typing import Optional, Any, List, Dict

class PageBase(BaseModel):
    slug: str
    title: str
    content: Optional[str] = None
    content_json: Any
    status: str = "DRAFT"
    is_active: bool = True
    min_rank: int = 0
    published_at: datetime
    expired_at: Optional[datetime] = None
    redirect_url: Optional[str] = None
    options: Dict[str, Any] = {}

    @field_validator('options', mode='before')
    @classmethod
    def default_options_dict(cls, v):
        return v if isinstance(v, dict) else {}

    @field_validator('slug')
    @classmethod
    def slug_not_empty(cls, v):
        if not v or not v.strip():
            raise ValueError('슬러그는 비어둘 수 없습니다.')
        return v

    @field_validator('expired_at', mode='before')
    @classmethod
    def empty_expired_to_none(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

    @field_validator('published_at', mode='before')
    @classmethod
    def empty_published_to_default(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

class PageCreate(PageBase):
    published_at: Optional[datetime] = None

    @field_validator('published_at', mode='after')
    @classmethod
    def default_published_now(cls, v):
        return v or datetime.now()

class PageUpdate(PageBase):
    id: int
    slug: Optional[str] = None
    title: Optional[str] = None
    content: Optional[str] = None
    content_json: Optional[Any] = None
    status: Optional[str] = None
    is_active: Optional[bool] = None
    min_rank: Optional[int] = None
    published_at: Optional[datetime] = None
    expired_at: Optional[datetime] = None
    redirect_url: Optional[str] = None
    options: Optional[Dict[str, Any]] = None

class PageFooterSnippet(BaseModel):
    id: int
    slug: str
    title: str
    content: Optional[str] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

class PageResponse(PageBase):
    id: int
    allow_groups: List[str] = []
    deny_groups: List[str] = []
    footer_page: Optional[PageFooterSnippet] = None
    view_count: int
    created_at: datetime
    updated_at: datetime

    @field_validator('allow_groups', 'deny_groups', mode='before')
    @classmethod
    def default_groups_list(cls, v):
        return v if isinstance(v, list) else []

    model_config = ConfigDict(from_attributes=True)

class PageSimpleResponse(BaseModel):
    id: int
    slug: str
    title: str
    content: Optional[str] = None      # [v1.0.5] 본문 추가
    content_json: Optional[Any] = None # [v1.0.5] 본문 JSON 추가
    status: str
    is_active: bool = True
    min_rank: int = 0
    allow_groups: List[str] = []
    deny_groups: List[str] = []
    redirect_url: Optional[str] = None
    options: Dict[str, Any] = {}
    view_count: int = 0
    published_at: datetime
    expired_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @field_validator('allow_groups', 'deny_groups', mode='before')
    @classmethod
    def default_groups_list(cls, v):
        return v if isinstance(v, list) else []

    @field_validator('options', mode='before')
    @classmethod
    def default_simple_options_dict(cls, v):
        return v if isinstance(v, dict) else {}

    model_config = ConfigDict(from_attributes=True)
