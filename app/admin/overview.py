"""平台总览及经营数据接口。"""
from datetime import datetime, timedelta

from flask import jsonify, render_template, request

from app.models import Complaint, MerchantQualification, Order, User, db
from . import admin_bp, admin_required
from .services import complaint_summary


def _chart_data(days):
    if days not in ("7", "30", "90"):
        days = "30"
    since = datetime.now() - timedelta(days=int(days) - 1)
    user_daily = db.session.query(db.func.date(User.created_at), db.func.count(User.id)).filter(
        User.created_at >= since, User.role == "user"
    ).group_by(db.func.date(User.created_at)).all()
    order_daily = db.session.query(db.func.date(Order.created_at), db.func.count(Order.id)).filter(
        Order.created_at >= since
    ).group_by(db.func.date(Order.created_at)).all()
    labels = [(since + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(int(days))]
    user_counts = {str(day): count for day, count in user_daily}
    order_counts = {str(day): count for day, count in order_daily}
    return {
        "days": labels,
        "users": [user_counts.get(day, 0) for day in labels],
        "orders": [order_counts.get(day, 0) for day in labels],
    }


@admin_bp.route("/")
@admin_required
def home():
    complaints = Complaint.query.order_by(Complaint.id.desc()).limit(5).all()
    days = request.args.get("days", "30")
    if days not in ("7", "30", "90"):
        days = "30"
    stats = {
        "users": User.query.filter_by(role="user").count(),
        "merchants": User.query.filter_by(role="merchant").count(),
        "pending_qualifications": MerchantQualification.query.filter_by(status="待审核").count(),
        "pending_complaints": Complaint.query.filter_by(status="待处理").count(),
        "resolved_complaints": Complaint.query.filter_by(status="已处理").count(),
        "approved_qualifications": MerchantQualification.query.filter_by(status="通过").count(),
        "rejected_qualifications": MerchantQualification.query.filter_by(status="驳回").count(),
        "logistics": User.query.filter_by(role="logistics").count(),
        "orders": Order.query.count(),
        "revenue": db.session.query(db.func.coalesce(db.func.sum(Order.total_price), 0)).filter(
            Order.status.in_(["已完成", "运输中"])
        ).scalar() or 0,
    }
    stats["pending"] = stats["pending_qualifications"] + stats["pending_complaints"]
    complainants = {u.id: u for u in User.query.filter(
        User.id.in_([c.user_id for c in complaints if c.user_id])
    ).all()} if complaints else {}
    complaint_summaries = {c.id: complaint_summary(c.content) for c in complaints}
    return render_template(
        "admin/home.html", stats=stats, complaints=complaints,
        complainants=complainants, complaint_summaries=complaint_summaries,
        days=days, chart_data=_chart_data(days),
    )


@admin_bp.route("/chart-data")
@admin_required
def chart_data():
    return jsonify(_chart_data(request.args.get("days", "30")))


@admin_bp.route("/dashboard")
@admin_required
def dashboard():
    stats = {
        "users": User.query.filter_by(role="user").count(),
        "merchants": User.query.filter_by(role="merchant").count(),
        "orders": Order.query.count(),
        "revenue": db.session.query(db.func.coalesce(db.func.sum(Order.total_price), 0)).filter(
            Order.status.in_(["已完成", "运输中"])
        ).scalar() or 0,
    }
    stats["pending"] = MerchantQualification.query.filter_by(status="待审核").count() + Complaint.query.filter_by(status="待处理").count()
    return render_template("admin/dashboard.html", stats=stats)


@admin_bp.route("/review")
@admin_required
def review_center():
    from flask import redirect, url_for
    return redirect(url_for("admin.qualifications"))
