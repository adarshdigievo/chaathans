"""Owner controls for a manual follow-up that has not started."""
from pydantic import Field

from .browser_evidence import image_references
from .models import Input
from .store import Problem


class QueuedEdit(Input):
    previous: str = Field(max_length=64000)
    content: str = Field(max_length=64000)


def pending(host, identifier):
    run = host.store.get("run", identifier)
    if run["origin"] != "user" or run["status"] != "queued" or identifier in host.active or not run.get("message_id"):
        raise Problem(409, "This follow-up is no longer in the queue.")
    return run


def edit(host, identifier, request):
    from .host import turn_title

    store = host.store
    with store.transaction():
        run = pending(host, identifier)
        message = store.get("message", run["message_id"])
        if message["content"] != request.previous:
            raise Problem(409, "The queued message changed. Reopen it to edit the latest version.")
        content = request.content.strip()
        if run.get("native_command"):
            from .chat_commands import check_invocation
            check_invocation(content, run["native_command"])
        files = message.get("attachments") or []
        if not content and not files:
            raise Problem(422, "Write a message or keep an attached file.")
        if image_references(content) != image_references(message["content"]):
            raise Problem(422, "Keep the existing screenshot references when editing this queued message.")
        store.update("message", message["id"], content=content)
        run = store.update("run", identifier, title=turn_title(content, files[0]["name"] if files else run["title"]))
        store.update("chat", run["chat_id"])
        store.event(identifier, {"type": "queue_edit", "text": "You edited the queued follow-up."})
    return run
