"""Direct human-to-human Client <-> Freelancer messaging & unified notifications router."""
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import marketplace_store as ms, store

router = APIRouter(prefix="/api", tags=["Direct Messaging & Notifications"])


def _need_user(request: Request) -> dict:
    user = store.user_for(request.cookies.get("tn_session"))
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    return user


class CreateConversationIn(BaseModel):
    target_user_id: Optional[int] = None
    service_id: Optional[int] = None
    project_id: Optional[int] = None
    neg_id: Optional[str] = None
    title: Optional[str] = Field(default=None, max_length=160)


@router.post("/messages/conversations")
def create_or_open_conversation(body: CreateConversationIn, request: Request):
    user = _need_user(request)
    uid = user["id"]

    svc = ms.get_service(body.service_id) if body.service_id else None
    proj = ms.get_project(body.project_id) if body.project_id else None

    if proj:
        if uid not in (proj["client_id"], proj["freelancer_id"]):
            raise HTTPException(403, "Unauthorized access to this project conversation.")
        client_id = proj["client_id"]
        freelancer_id = proj["freelancer_id"]
        service_id = proj["service_id"]
        title = proj["title"]
    elif svc:
        freelancer_id = svc["freelancer_id"]
        if uid == freelancer_id:
            if not body.target_user_id or body.target_user_id == uid:
                raise HTTPException(409, "You cannot message yourself.")
            client_id = body.target_user_id
        else:
            client_id = uid
        service_id = svc["id"]
        title = svc["title"]
    elif body.target_user_id:
        if body.target_user_id == uid:
            raise HTTPException(409, "You cannot message yourself.")
        target = ms.get_user_basic(body.target_user_id)
        if not target:
            raise HTTPException(404, "User not found.")
        my_role = ms.get_profile(uid)["role"]
        target_role = ms.get_profile(body.target_user_id)["role"]
        if my_role == "freelancer" and target_role == "client":
            client_id, freelancer_id = body.target_user_id, uid
        else:
            client_id, freelancer_id = uid, body.target_user_id
        service_id = body.service_id
        title = (body.title or "Direct Inquiry")[:160]
    else:
        raise HTTPException(422, "Provide service_id, project_id, or target_user_id.")

    if client_id == freelancer_id:
        raise HTTPException(409, "You cannot message yourself.")

    conv = ms.get_or_create_conversation(
        client_id=client_id,
        freelancer_id=freelancer_id,
        service_id=service_id,
        project_id=body.project_id,
        neg_id=body.neg_id,
        title=title,
    )
    convs = ms.list_conversations_for_user(uid)
    full = next((c for c in convs if c["id"] == conv["id"]), conv)
    return {"conversation": full}


@router.get("/messages/conversations")
def list_conversations(request: Request):
    user = _need_user(request)
    return {"conversations": ms.list_conversations_for_user(user["id"])}


@router.get("/messages/unread-count")
def get_unread_count(request: Request):
    user = _need_user(request)
    return {"unread_count": ms.count_unread_messages(user["id"])}


@router.get("/messages/conversations/{conv_id}")
def get_conversation_detail(conv_id: int, request: Request, after_id: int = 0):
    user = _need_user(request)
    try:
        conv = ms.get_conversation_for_user(conv_id, user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    if not conv:
        raise HTTPException(404, "Conversation not found.")
    convs = ms.list_conversations_for_user(user["id"])
    meta = next((c for c in convs if c["id"] == conv_id), conv)
    msgs = ms.list_messages(conv_id, after_id=after_id)
    return {"conversation": meta, "messages": msgs}


class SendMessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    client_message_id: Optional[str] = Field(default=None, max_length=80)


@router.post("/messages/conversations/{conv_id}/messages")
def post_message(conv_id: int, body: SendMessageIn, request: Request):
    user = _need_user(request)
    try:
        conv = ms.get_conversation_for_user(conv_id, user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    if not conv:
        raise HTTPException(404, "Conversation not found.")

    clean_msg = body.message.strip()
    if not clean_msg:
        raise HTTPException(422, "Message cannot be empty.")

    msg, created_new = ms.send_direct_message(
        conv_id=conv_id,
        sender_id=user["id"],
        message=clean_msg,
        client_message_id=body.client_message_id,
    )
    if created_new:
        recipient_id = conv["freelancer_id"] if user["id"] == conv["client_id"] else conv["client_id"]
        ms.add_notification(
            user_id=recipient_id,
            kind="direct_message",
            title=f"New message from {user['name']}",
            body=clean_msg[:180],
            target_type="conversation",
            target_id=str(conv_id),
        )
    return {"ok": True, "message": msg, "deduplicated": not created_new}


@router.post("/messages/conversations/{conv_id}/read")
def mark_read(conv_id: int, request: Request):
    user = _need_user(request)
    try:
        conv = ms.get_conversation_for_user(conv_id, user["id"])
    except PermissionError as e:
        raise HTTPException(403, str(e))
    if not conv:
        raise HTTPException(404, "Conversation not found.")
    updated = ms.mark_conversation_read(conv_id, user["id"])
    return {"ok": True, "marked": updated}


@router.get("/notifications")
def get_my_notifications(request: Request):
    user = _need_user(request)
    items = ms.list_notifications(user["id"])
    unread = sum(1 for n in items if not n.get("read_at"))
    return {"notifications": items, "unread_count": unread}


class MarkNotifReadIn(BaseModel):
    notification_id: Optional[int] = None


@router.post("/notifications/read")
def mark_notifs_read(body: MarkNotifReadIn, request: Request):
    user = _need_user(request)
    ms.mark_notifications_read(user["id"], body.notification_id)
    return {"ok": True}
