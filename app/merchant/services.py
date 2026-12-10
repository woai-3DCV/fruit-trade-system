"""商家端售后争议提交服务。"""
import json
import os
import uuid

from flask import current_app
from werkzeug.utils import secure_filename

from app.models import Complaint, db


ALLOWED_EVIDENCE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}


def submit_aftersale_dispute(merchant_id, after_sale_id, category, details, files):
    """保存商家提交的争议说明和图片，并创建平台投诉工单。"""
    category = (category or "").strip()
    details = (details or "").strip()
    allowed_categories = {
        "用户恶意申请售后", "用户提供材料不实", "商品签收后损坏",
        "商品与页面描述一致", "用户拒绝配合退货", "恶意评价或不当言论",
        "其他商家经营争议", "其他",
    }
    if category not in allowed_categories:
        raise ValueError("请选择纠纷分类")
    if len(details) < 5:
        raise ValueError("请至少填写 5 个字的纠纷详情")
    if len(details) > 1200:
        raise ValueError("纠纷详情不能超过 1200 个字")

    selected_files = [file for file in files if file and file.filename]
    if len(selected_files) > 3:
        raise ValueError("最多上传 3 张证据图片")

    marker = f"【售后争议#{after_sale_id}】"
    previous = Complaint.query.filter(
        Complaint.content.contains(marker), Complaint.user_id == merchant_id
    ).order_by(Complaint.id.desc()).all()
    if previous and previous[0].status != "已处理":
        raise ValueError("该平台投诉正在处理中")
    if len(previous) >= 2:
        raise ValueError("该售后最多可提交两次平台投诉")

    validated_files = []
    for image in selected_files:
        original_name = secure_filename(image.filename)
        extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
        if extension not in ALLOWED_EVIDENCE_EXTENSIONS:
            raise ValueError("证据图片仅支持 JPG、PNG 或 WebP 格式")
        image.stream.seek(0, os.SEEK_END)
        size = image.stream.tell()
        image.stream.seek(0)
        if size > 5 * 1024 * 1024:
            raise ValueError("每张证据图片不能超过 5MB")
        validated_files.append((extension, image.read()))

    saved_paths = []
    upload_dir = os.path.join(current_app.static_folder, "dispute_evidence")
    os.makedirs(upload_dir, exist_ok=True)
    for extension, contents in validated_files:
        filename = f"{uuid.uuid4().hex}.{extension}"
        with open(os.path.join(upload_dir, filename), "wb") as image_file:
            image_file.write(contents)
        saved_paths.append(f"dispute_evidence/{filename}")
    payload = {
        "售后单号": after_sale_id,
        "提交方": "商家",
        "纠纷分类": category,
        "纠纷详情": details,
        "证据图片": saved_paths,
    }
    complaint = Complaint(
        user_id=merchant_id,
        content=marker + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        status="待处理",
    )
    db.session.add(complaint)
    db.session.commit()
    return complaint
