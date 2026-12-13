"""平台管理端共享的投诉业务服务。"""
import json

from app.models import Complaint, db


def complaint_summary(content):
    """把新旧格式的售后投诉内容整理成可读字段。"""
    content = (content or "").split("【平台处理】", 1)[0]
    prefix = "【售后争议#"
    if not content.startswith(prefix) or "】" not in content:
        return None

    marker, payload = content[len(prefix):].split("】", 1)
    try:
        after_sale_id = int(marker)
    except ValueError:
        after_sale_id = marker

    try:
        details = json.loads(payload)
    except (TypeError, ValueError):
        details = {}

    if details:
        return {
            "after_sale_id": after_sale_id,
            "side": details.get("提交方") or "用户",
            "category": details.get("纠纷分类") or "未填写",
            "description": details.get("纠纷详情") or details.get("证据/说明") or "",
            "images": details.get("证据图片") or [],
        }

    side = "商家" if "商家方申诉" in payload else "用户"
    category = "未填写"
    if "纠纷分类：" in payload:
        category = payload.split("纠纷分类：", 1)[1].split("；", 1)[0].strip() or "未填写"
    description = payload.split("证据/说明：", 1)[-1].strip() if "证据/说明：" in payload else payload.strip()
    if description.startswith("申诉；"):
        description = description[len("申诉；"):].strip()
    return {
        "after_sale_id": after_sale_id,
        "side": side,
        "category": category,
        "description": description,
        "images": [],
    }

def submit_after_sale_dispute(user_id, after_sale_id, side, evidence):
    """创建与已结束售后相关的争议工单；证据以文字描述保存。"""
    evidence = (evidence or "").strip()
    if not evidence:
        raise ValueError("请填写争议说明或证据描述")
    marker = f"【售后争议#{after_sale_id}】"
    if Complaint.query.filter(Complaint.content.contains(marker), Complaint.user_id == user_id).first():
        raise ValueError("该售后争议已提交")
    content = f"{marker}{side}方申诉；证据/说明：{evidence[:180]}"
    item = Complaint(user_id=user_id, content=content, status="待处理")
    db.session.add(item)
    db.session.commit()
    return item
