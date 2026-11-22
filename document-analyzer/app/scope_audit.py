"""Append conflict transitions in the same transaction as the domain change."""

from app.db import WorkspaceEvent
from app.scope_common import topic_state


def record_conflict_transition(
    db, row, before_conflict, meta, reason, before_state=None, decision_id=None
):
    after_conflict = bool(meta.has_conflict)
    if bool(before_conflict) == after_conflict:
        return
    if after_conflict:
        title = "新证据与原确认冲突"
        description = f"{row.name}：已保留原确认，等待你澄清。"
    elif reason == "EVIDENCE_CHANGED":
        title = "活动证据冲突已变化"
        description = f"{row.name}：当前活动资料不再呈现原冲突，已有确认记录保留。"
    elif reason == "USER_REVOKED":
        title = "撤销确认后解除冲突"
        description = f"{row.name}：已撤销原确认，当前讲授范围重新待定。"
    else:
        title = "已澄清证据冲突"
        description = f"{row.name}：已根据你的明确回答记录讲授范围。"
    after = topic_state(row).model_dump(mode="json")
    before = before_state.model_dump(mode="json") if before_state is not None else after.copy()
    db.add(
        WorkspaceEvent(
            course_id=row.course_id,
            kind="CONFLICT",
            title=title,
            detail={
                "topic_id": str(row.id),
                "topic_name": row.name,
                "description": description,
                "reason": reason,
                "decision_id": str(decision_id) if decision_id else None,
                "before": {**before, "has_conflict": bool(before_conflict)},
                "after": {**after, "has_conflict": after_conflict},
            },
        )
    )
