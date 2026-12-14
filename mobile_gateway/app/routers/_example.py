"""Template for a feature module (ignored: names starting with "_" are not mounted).

from fastapi import APIRouter, Depends
from ..deps import ApiError, MemberContext, member_ctx, staff_with, store

SCHEMA = '''
CREATE TABLE IF NOT EXISTS example_items (id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL);
'''
router = APIRouter()

@router.get("/v1/example")
async def list_items(ctx: MemberContext = Depends(member_ctx)):
    return {"items": []}

@router.get("/v1/admin/example")
async def admin_items(staff: str = Depends(staff_with("READ_CLIENT"))):
    return {"items": []}
"""
