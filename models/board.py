"""
============================================================================
[게시판 및 콘텐츠 관리(CMS) 모델 (models/board.py)]
============================================================================

💡 이 파일의 역할:
게시판 설정(BoardConfig), 게시글(Post), 댓글(Comment), 반응/좋아요(PostReaction),
태그(Tag), 열람 기록(PostRead) 및 다대다 조인 테이블(post_tag)을 정의합니다.
"""

from datetime import datetime
from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, Boolean, Table, UniqueConstraint, Index
from sqlalchemy.orm import relationship, backref
from models.base import Base, JSONType

# --- N:M 다대다 조인 테이블 ---
post_tag = Table(
    'post_tag',
    Base.metadata,
    Column('post_id', Integer, ForeignKey('post.id'), primary_key=True),
    Column('tag_id', Integer, ForeignKey('tag.id'), primary_key=True)
)


class BoardConfig(Base):
    """게시판 설정 마스터 모델 (슬러그, 레이아웃, 권한 등)"""
    __tablename__ = "board_config"

    id = Column(Integer, primary_key=True)
    slug = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=False)
    description = Column(String, nullable=True)
    layout_type = Column(String, default="list")
    service_instance_id = Column(Integer, ForeignKey("service_instance.id"), nullable=True)
    service_app_ids = Column(JSONType, default=list)
    
    items_per_page = Column(Integer, default=10)
    next_seq = Column(Integer, nullable=False, default=1)
    fields_def = Column(JSONType, default=list) 
    options = Column(JSONType, default=dict)
    
    perm_read = Column(JSONType, default={"ROLE_GUEST": "GLOBAL"})
    perm_write = Column(JSONType, default={"ROLE_USER": "GLOBAL"})
    
    # 🛡️ 4단계 권한 및 그룹 정책 (정책재정의.md)
    min_read_rank = Column(Integer, default=0, nullable=False)        # 4단계: 읽기 최소 랭킹 (0~9)
    min_write_rank = Column(Integer, default=2, nullable=False)       # 4단계: 쓰기 최소 랭킹 (0~9)
    allow_groups = Column(JSONType, default=list, nullable=False)        # 3단계: 허용 그룹 (소속 시 랭킹 무관 즉시 허용)
    deny_groups = Column(JSONType, default=list, nullable=False)         # 2단계: 차단 그룹 (Deny-Wins)
    
    is_active = Column(Boolean, default=True)
    create_date = Column(DateTime, nullable=False, default=datetime.now)

    posts = relationship("Post", back_populates="board", cascade="all, delete-orphan")


class Post(Base):
    """게시글 본문 모델 (TipTap JSON 포맷 포함)"""
    __tablename__ = "post"
    __table_args__ = (
        UniqueConstraint("board_id", "board_seq", name="uq_post_board_seq"),
    )

    id = Column(Integer, primary_key=True)
    board_id = Column(Integer, ForeignKey("board_config.id"), nullable=False, index=True)
    board_seq = Column(Integer, nullable=False, default=1, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String, nullable=False)
    content = Column(Text, nullable=True)
    content_json = Column(JSONType, nullable=False, default=dict) # TipTap 에디터 JSON 데이터
    extra_data = Column(JSONType, default=dict)
    
    status = Column(String, default="published")
    view_count = Column(Integer, default=0)
    create_date = Column(DateTime, default=datetime.now)
    modify_date = Column(DateTime, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False, index=True)
    delete_date = Column(DateTime, nullable=True)

    user = relationship("User", back_populates="posts")
    board = relationship("BoardConfig", back_populates="posts")
    comments = relationship("Comment", back_populates="post", cascade="all, delete-orphan")
    tags = relationship("Tag", secondary=post_tag, backref="posts")
    read_histories = relationship("PostRead", back_populates="post", cascade="all, delete-orphan")
    reactions = relationship("PostReaction", back_populates="post", cascade="all, delete-orphan")


class PostReaction(Base):
    """게시글 추천/비추천 반응 모델"""
    __tablename__ = "post_reaction"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    post_id = Column(Integer, ForeignKey("post.id"), primary_key=True)
    reaction_type = Column(String, nullable=False) # 'like', 'dislike', 'soso'

    post = relationship("Post", back_populates="reactions")
    user = relationship("User", backref="post_reactions")


class Tag(Base):
    """게시글 태그 모델"""
    __tablename__ = "tag"

    id = Column(Integer, primary_key=True)
    name = Column(String, unique=True, nullable=False)
    color = Column(String, nullable=True)


class Comment(Base):
    """게시글 댓글 및 대댓글(계층형) 모델"""
    __tablename__ = "comment"

    id = Column(Integer, primary_key=True)
    post_id = Column(Integer, ForeignKey("post.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey("comment.id"), nullable=True)
    content = Column(Text, nullable=False)
    is_secret = Column(Boolean, default=False, nullable=False, server_default="false")
    is_deleted = Column(Boolean, default=False, nullable=False, server_default="false", index=True)
    delete_date = Column(DateTime, nullable=True)
    create_date = Column(DateTime, default=datetime.now)
    modify_date = Column(DateTime, nullable=True)

    post = relationship("Post", back_populates="comments")
    user = relationship("User", back_populates="comments")
    sub_comments = relationship("Comment", backref=backref("parent", remote_side=[id]), cascade="all, delete-orphan")


class PostRead(Base):
    """게시글 열람 이력 및 조회수 중복 방지 모델"""
    __tablename__ = "post_read"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    post_id = Column(Integer, ForeignKey("post.id"), nullable=False)
    first_read_at = Column(DateTime, default=datetime.now)
    last_read_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    read_count = Column(Integer, default=1)
    device_category = Column(String, nullable=True)

    user = relationship("User", back_populates="read_histories")
    post = relationship("Post", back_populates="read_histories")

    __table_args__ = (UniqueConstraint('user_id', 'post_id', name='uq_user_post_read'),)


class PostServiceEntry(Base):
    """게시글 연동 서비스 앱 공용 통합 원장 테이블
    (reaction, read_receipt, signature, attendance, vote, approval, rating, checklist, bookmark, subscribe, share, report)
    """
    __tablename__ = "post_service_entry"

    id = Column(Integer, primary_key=True, index=True)
    post_id = Column(Integer, ForeignKey("post.id", ondelete="CASCADE"), nullable=False, index=True)
    service_id = Column(String(40), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    value_str = Column(String(120), nullable=True)
    value_num = Column(Integer, nullable=True)
    payload_json = Column(JSONType, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, nullable=False)

    post = relationship("Post", backref=backref("service_entries", cascade="all, delete-orphan"))
    user = relationship("User", backref="post_service_entries")

    __table_args__ = (
        UniqueConstraint("post_id", "service_id", "user_id", name="uq_post_service_user"),
        Index("ix_post_service_lookup", "post_id", "service_id"),
    )
