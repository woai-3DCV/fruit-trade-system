"""用户端售后争议材料提交。"""
import json
import os
import uuid

from flask import current_app
from werkzeug.utils import secure_filename

from app.models import Complaint, db


ALLOWED_EVIDENCE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
ALLOWED_DISPUTE_CATEGORIES = {
    "商品质量问题", "实物与页面描述不符", "缺件或错发商品",
    "配送延误或运输损坏", "退款金额或进度争议", "商家拒绝售后",
    "其他",
}


def submit_after_sale_dispute(user_id, after_sale_id, category, details, files):
    """保存用户提交的分类、详情和图片证据，并创建投诉工单。"""
    category = (category or "").strip()
    details = (details or "").strip()
    if category not in ALLOWED_DISPUTE_CATEGORIES:
        raise ValueError("请选择纠纷分类")
    if len(details) < 5:
        raise ValueError("请至少填写 5 个字的纠纷详情")
    if len(details) > 1200:
        raise ValueError("纠纷详情不能超过 1200 个字")

    selected_files = [file for file in files if file and file.filename]
    if len(selected_files) > 3:
        raise ValueError("最多上传 3 张证据图片")
    marker = f"【售后争议#{after_sale_id}】"
    if Complaint.query.filter(Complaint.content.contains(marker), Complaint.user_id == user_id).first():
        raise ValueError("该售后争议已提交")

    validated_files = []
    for image in selected_files:
        filename = secure_filename(image.filename)
        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        if extension not in ALLOWED_EVIDENCE_EXTENSIONS:
            raise ValueError("证据图片仅支持 JPG、PNG 或 WebP 格式")
        image.stream.seek(0, os.SEEK_END)
        size = image.stream.tell()
        image.stream.seek(0)
        if size > 5 * 1024 * 1024:
            raise ValueError("每张证据图片不能超过 5MB")
        validated_files.append((extension, image.read()))

    upload_dir = os.path.join(current_app.static_folder, "dispute_evidence")
    os.makedirs(upload_dir, exist_ok=True)
    saved_paths = []
    for extension, contents in validated_files:
        image_name = f"{uuid.uuid4().hex}.{extension}"
        with open(os.path.join(upload_dir, image_name), "wb") as image_file:
            image_file.write(contents)
        saved_paths.append(f"dispute_evidence/{image_name}")

    payload = {
        "售后单号": after_sale_id,
        "提交方": "用户",
        "纠纷分类": category,
        "纠纷详情": details,
        "证据图片": saved_paths,
    }
    complaint = Complaint(
        user_id=user_id,
        content=marker + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        status="待处理",
    )
    db.session.add(complaint)
    db.session.commit()
    return complaint
