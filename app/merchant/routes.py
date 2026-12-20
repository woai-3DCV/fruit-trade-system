"""商家端路由（B 负责）。

模块：商品管理、批次入库、库存预警（含智能补货建议）、待发货订单（含超时预警）、
      单笔/批量发货、售后审核、销售报表（含售后统计、滞销分析、复购分析）。

只能在 app/merchant/ 和 templates/merchant/ 下写代码。
app/__init__.py 和 app/models.py 是共享文件，不能修改。
所有样式引用 static/style.css，不要自己写配色/按钮样式。
"""
from flask import Blueprint, current_app, render_template, request, redirect, url_for, flash
from datetime import datetime, timedelta, date
from sqlalchemy import func
import json
import math

from app.auth import activate_role_session
from app.merchant.services import submit_aftersale_dispute

from app.models import (
    db, User, Fruit, FruitBatch, Order, AfterSale, Complaint, Logistics, Message,
    Review, SeckillActivity, MerchantQualification,
)

# ============================================================
# 业务规则常量（只读，不修改 models）
# ============================================================
SAFETY_STOCK_DEFAULT = 5           # FR-04/FR-09 安全库存基准
EXPIRING_WARN_DAYS = 7              # FR-04.2 临期预警窗口
SHIP_TIMEOUT_GENERAL_HOURS = 48     # FR-10 一般超时
SHIP_TIMEOUT_SEVERE_HOURS = 72      # FR-10 严重超时
STAGNANT_SALES_30D = 5              # FR-13 滞销判定：近30天销量 ≤ 5
STAGNANT_STOCK = 20                 # FR-13 滞销判定：库存 ≥ 20
STAGNANT_TURNOVER_DAYS = 30         # FR-13 周转天数阈值
BATCH_SHIP_MAX = 50                 # FR-11 批量发货单次上限
REPLENISH_CYCLE_DAYS = 3            # FR-09 补货周期
SAFETY_DAYS = 2                     # FR-09 安全天数
SALES_WINDOW_DAYS = 30              # 销量统计窗口
REPURCHASE_WINDOW_DAYS = 30         # FR-14 复购统计窗口
REPURCHASE_MIN = 2                  # FR-14 复购判定次数
REVIEW_REPLY_MARKER = "【商家回复】"  # 评价内商家回复的标记（Review 无回复字段，追加进 content）


def dispute_category(content):
    """从投诉工单内容中取出纠纷分类，兼容早期未保存分类的工单。"""
    payload = content.split("】", 1)[-1].split("【平台处理】", 1)[0]
    try:
        details = json.loads(payload)
    except (TypeError, ValueError):
        if "纠纷分类：" in payload:
            return payload.split("纠纷分类：", 1)[1].split("；", 1)[0].strip() or "未填写"
        return "未填写"
    return details.get("纠纷分类") or "未填写"


merchant_bp = Blueprint("merchant", __name__, url_prefix="/merchant")


# ============================================================
# 辅助函数
# ============================================================

def _parse_dt(s):
    """解析 <input type="datetime-local"> 提交的时间。

    浏览器提交格式为 "2026-12-05T10:00"（T 分隔），
    也兼容手输的 "2026-12-05 10:00"（空格分隔）。
    """
    s = (s or "").strip().replace("T", " ")
    return datetime.strptime(s, "%Y-%m-%d %H:%M")


def _merchant_id():
    """当前商家 user_id；未登录或身份不符返回 None。"""
    return activate_role_session("merchant")


def _require_merchant():
    """未登录或非商家身份时 flash 并返回 None，否则返回商家 user_id。"""
    mid = _merchant_id()
    if mid is None:
        flash("请先登录商家账号", "error")
        return None
    return mid


def _merchant_approved(mid):
    """判断商家是否已通过资质审核。

    规则：存在状态为「通过」的资质记录视为已审核；
    若无任何资质记录（历史预置账号），视为已审核，避免破坏现有演示数据。
    """
    quals = MerchantQualification.query.filter_by(merchant_id=mid).all()
    if not quals:
        return True  # 无记录 = 历史账号，直接放行
    return any(q.status == "通过" for q in quals)


def _now():
    """本地时间，避免 UTC/本地不一致。"""
    return datetime.now()


def _sales_sum(fruit_id, days):
    """某水果近 N 天已完成（运输中/已完成）订单销量之和。"""
    cutoff = _now() - timedelta(days=days)
    rows = (Order.query
            .filter_by(fruit_id=fruit_id)
            .filter(Order.status.in_(["运输中", "已完成"]))
            .filter((Order.paid_at >= cutoff) | (Order.created_at >= cutoff))
            .with_entities(func.coalesce(func.sum(Order.quantity), 0))
            .scalar())
    return int(rows or 0)


# ============================================================
# home — 工作台总览
# ============================================================

@merchant_bp.route("/")
def home():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))
    now = _now()

    fruits = Fruit.query.filter_by(merchant_id=mid).all()
    fruit_count = len(fruits)
    on_sale_count = sum(1 for f in fruits if f.is_on_sale)
    off_sale_count = fruit_count - on_sale_count

    # 待发货订单数 + 超时分级
    pending = Order.query.join(Fruit).filter(
        Fruit.merchant_id == mid, Order.status == "待发货"
    ).all()
    pending_count = len(pending)

    timeout_general = timeout_severe = 0
    for o in pending:
        wait_hours = (now - (o.paid_at or o.created_at)).total_seconds() / 3600
        if wait_hours >= SHIP_TIMEOUT_SEVERE_HOURS:
            timeout_severe += 1
        elif wait_hours >= SHIP_TIMEOUT_GENERAL_HOURS:
            timeout_general += 1

    # 库存不足
    low_stock_count = sum(1 for f in fruits if (f.stock or 0) <= SAFETY_STOCK_DEFAULT)

    # 临期批次：stock > 0 且 剩余天数 ∈ [0, 7]
    batches = FruitBatch.query.join(Fruit).filter(Fruit.merchant_id == mid).all()
    expiring_count = 0
    for b in batches:
        if b.stock > 0 and b.expire_date:
            days = (b.expire_date - now).days
            if 0 <= days <= EXPIRING_WARN_DAYS:
                expiring_count += 1

    # 售后待处理
    pending_aftersale = (AfterSale.query
        .join(Order).join(Fruit)
        .filter(Fruit.merchant_id == mid, AfterSale.status == "待处理")
        .count())

    # 今日销售额（已发货/已完成的实付订单）
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_sales = (Order.query.join(Fruit)
        .filter(Fruit.merchant_id == mid,
                Order.status.in_(["运输中", "已完成"]),
                Order.paid_at >= today_start)
        .with_entities(func.coalesce(func.sum(Order.total_price), 0))
        .scalar()) or 0
    today_order_count = (Order.query.join(Fruit)
        .filter(Fruit.merchant_id == mid,
                Order.status.in_(["运输中", "已完成"]),
                Order.paid_at >= today_start)
        .count())

    return render_template(
        "merchant/home.html",
        fruit_count=fruit_count, on_sale_count=on_sale_count, off_sale_count=off_sale_count,
        pending_order_count=pending_count,
        timeout_general=timeout_general, timeout_severe=timeout_severe,
        low_stock_count=low_stock_count, expiring_count=expiring_count,
        pending_aftersale=pending_aftersale,
        today_sales=today_sales, today_order_count=today_order_count,
    )


# ============================================================
# UC2 管理水果商品 — 列表 / 新增 / 编辑 / 上下架
# ============================================================

@merchant_bp.route("/fruits")
def fruits_list():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    status = request.args.get("status", "全部")
    keyword = (request.args.get("q") or "").strip()
    cat = request.args.get("cat", "")

    q = Fruit.query.filter_by(merchant_id=mid)
    if status == "上架":
        q = q.filter_by(is_on_sale=True)
    elif status == "下架":
        q = q.filter_by(is_on_sale=False)
    if cat:
        q = q.filter_by(category=cat)
    if keyword:
        like = f"%{keyword}%"
        q = q.filter(db.or_(Fruit.name.like(like), Fruit.origin.like(like), Fruit.sub_category.like(like)))

    fruits = q.order_by(Fruit.id.desc()).all()

    # 每个水果的评价聚合（不改 models.py，运行时挂 _review_count / _review_avg）
    if fruits:
        fid_list = [f.id for f in fruits]
        review_rows = (db.session.query(
                          Review.fruit_id,
                          func.count(Review.id).label("cnt"),
                          func.round(func.avg(Review.rating), 1).label("avg"))
                       .filter(Review.fruit_id.in_(fid_list))
                       .group_by(Review.fruit_id).all())
        review_map = {r.fruit_id: r for r in review_rows}
        for f in fruits:
            row = review_map.get(f.id)
            if row:
                f._review_count = int(row.cnt or 0)
                f._review_avg = float(row.avg or 0)
            else:
                f._review_count = 0
                f._review_avg = 0.0

    categories = sorted(set(r[0] for r in
        db.session.query(Fruit.category).filter_by(merchant_id=mid).distinct().all()))
    return render_template(
        "merchant/fruits.html",
        fruits=fruits, categories=categories,
        current_status=status, current_cat=cat, keyword=keyword,
    )


@merchant_bp.route("/fruits/new", methods=["GET", "POST"])
def fruit_new():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    # 资质审核门槛：注册的商家需平台审核通过后才能上架商品
    if not _merchant_approved(mid):
        flash("您的商家资质尚未通过审核，请等待平台管理员审核后再上架商品", "error")
        return redirect(url_for("merchant.home"))

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        category = (request.form.get("category") or "").strip()
        sub_category = (request.form.get("sub_category") or "").strip()
        emoji = (request.form.get("emoji") or "🍎").strip()
        image_url = (request.form.get("image_url") or "").strip()
        origin = (request.form.get("origin") or "").strip()
        try:
            price = float(request.form.get("price") or 0)
        except ValueError:
            price = 0
        try:
            stock = int(request.form.get("stock") or 0)
        except ValueError:
            stock = 0
        is_on_sale = request.form.get("is_on_sale") == "on"

        # 校验
        if not name:
            flash("商品名称必填", "error")
        elif price <= 0:
            flash("单价必须大于 0", "error")
        elif stock < 0:
            flash("库存不能为负", "error")
        else:
            fruit = Fruit(
                name=name, category=category, sub_category=sub_category,
                emoji=emoji, image_url=image_url or None,
                origin=origin, price=price, stock=stock,
                is_on_sale=is_on_sale, merchant_id=mid,
            )
            db.session.add(fruit)
            db.session.commit()
            flash(f"已上架「{name}」", "success")
            return redirect(url_for("merchant.fruits_list"))

    return render_template("merchant/fruit_edit.html", fruit=None)


@merchant_bp.route("/fruits/<int:fruit_id>/edit", methods=["GET", "POST"])
def fruit_edit(fruit_id):
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    fruit = Fruit.query.filter_by(id=fruit_id, merchant_id=mid).first()
    if not fruit:
        flash("商品不存在", "error")
        return redirect(url_for("merchant.fruits_list"))

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        category = (request.form.get("category") or "").strip()
        sub_category = (request.form.get("sub_category") or "").strip()
        emoji = (request.form.get("emoji") or "🍎").strip()
        image_url = (request.form.get("image_url") or "").strip()
        origin = (request.form.get("origin") or "").strip()
        try:
            price = float(request.form.get("price") or 0)
        except ValueError:
            price = fruit.price or 0
        try:
            stock = int(request.form.get("stock") or 0)
        except ValueError:
            stock = fruit.stock or 0
        is_on_sale = request.form.get("is_on_sale") == "on"

        if not name:
            flash("商品名称必填", "error")
        elif price <= 0:
            flash("单价必须大于 0", "error")
        elif stock < 0:
            flash("库存不能为负", "error")
        else:
            fruit.name = name
            fruit.category = category
            fruit.sub_category = sub_category
            fruit.emoji = emoji
            fruit.image_url = image_url or None
            fruit.origin = origin
            fruit.price = price
            fruit.stock = stock
            fruit.is_on_sale = is_on_sale
            db.session.commit()
            flash("商品已更新", "success")
            return redirect(url_for("merchant.fruits_list"))

    return render_template("merchant/fruit_edit.html", fruit=fruit)


@merchant_bp.route("/fruits/<int:fruit_id>/toggle", methods=["POST"])
def fruit_toggle(fruit_id):
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    fruit = Fruit.query.filter_by(id=fruit_id, merchant_id=mid).first()
    if fruit:
        fruit.is_on_sale = not fruit.is_on_sale
        db.session.commit()
        flash(f"「{fruit.name}」已{'上架' if fruit.is_on_sale else '下架'}", "success")
    else:
        flash("商品不存在", "error")
    return redirect(url_for("merchant.fruits_list"))


def _split_review_content(r):
    """把评价正文拆成「用户原文 + 商家回复列表」（回复以标记追加在 content 里）。"""
    parts = (r.content or "").split(REVIEW_REPLY_MARKER)
    r._main_content = parts[0].strip()
    r._replies = [p.strip() for p in parts[1:] if p.strip()]


@merchant_bp.route("/fruits/<int:fruit_id>/detail")
def fruit_detail(fruit_id):
    """商家视角的商品详情 + 评价（结构与用户端商品详情页一致，增加回复评价）。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    fruit = Fruit.query.filter_by(id=fruit_id, merchant_id=mid).first()
    if not fruit:
        flash("商品不存在或不属于本店", "error")
        return redirect(url_for("merchant.fruits_list"))

    review_list = (Review.query.filter_by(fruit_id=fruit.id)
                   .order_by(Review.created_at.desc()).all())
    total = len(review_list)
    avg_rating = round(sum(r.rating or 0 for r in review_list) / total, 1) if total else 0
    rating_dist = {n: sum(1 for r in review_list if (r.rating or 0) == n) for n in [5, 4, 3, 2, 1]}

    user_ids = {r.user_id for r in review_list}
    u_map = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()} if user_ids else {}
    for r in review_list:
        r._u = u_map.get(r.user_id)
        _split_review_content(r)

    return render_template(
        "merchant/fruit_detail.html",
        fruit=fruit, reviews=review_list,
        total=total, avg_rating=avg_rating, rating_dist=rating_dist,
    )


@merchant_bp.route("/reviews/<int:review_id>/reply", methods=["POST"])
def review_reply(review_id):
    """回复用户评价：Review 表无回复字段，通过 Message 私信发送给评价用户。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    review = (Review.query.join(Fruit)
              .filter(Review.id == review_id, Fruit.merchant_id == mid).first())
    if not review:
        flash("评价不存在或不属于本店", "error")
        return redirect(url_for("merchant.reviews"))

    content = (request.form.get("content") or "").strip()
    if not content:
        flash("回复内容不能为空", "error")
        return redirect(url_for("merchant.fruit_detail", fruit_id=review.fruit_id))

    msg = Message(
        user_id=review.user_id,
        merchant_id=mid,
        fruit_id=review.fruit_id,
        sender_role="merchant",
        content=f"【回复你的评价】{content}",
    )
    db.session.add(msg)

    # 同时追加进评价正文（带标记），让用户端商品详情页等公开展示处也能看到商家回复
    review.content = (review.content or "").rstrip() + "\n" + REVIEW_REPLY_MARKER + content

    db.session.commit()
    flash("回复已发送：私信已通知用户，评价下也已公开展示", "success")
    return redirect(url_for("merchant.fruit_detail", fruit_id=review.fruit_id))


# ============================================================
# UC3 录入水果批次
# ============================================================

@merchant_bp.route("/batches")
def batches_list():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    batches = (FruitBatch.query
        .join(Fruit).filter(Fruit.merchant_id == mid)
        .order_by(FruitBatch.id.desc()).all())
    # FruitBatch 模型无 fruit 关系（只有 fruit_id），预先查映射
    fruit_map = {f.id: f for f in
                 Fruit.query.filter(Fruit.id.in_(set(b.fruit_id for b in batches))).all()}
    for b in batches:
        setattr(b, "fruit", fruit_map.get(b.fruit_id))
    return render_template("merchant/batches.html", batches=batches, now=_now())


@merchant_bp.route("/batches/new", methods=["GET", "POST"])
def batch_new():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    my_fruits = Fruit.query.filter_by(merchant_id=mid).order_by(Fruit.name).all()

    if request.method == "POST":
        try:
            fruit_id = int(request.form.get("fruit_id") or 0)
        except ValueError:
            fruit_id = 0
        batch_no = (request.form.get("batch_no") or "").strip()
        origin = (request.form.get("origin") or "").strip()
        pick_date_str = (request.form.get("pick_date") or "").strip()
        expire_date_str = (request.form.get("expire_date") or "").strip()
        try:
            quantity = int(request.form.get("quantity") or 0)
        except ValueError:
            quantity = 0

        # 前置校验
        fruit = Fruit.query.filter_by(id=fruit_id, merchant_id=mid).first()
        if not fruit:
            flash("请选择有效水果", "error")
        elif not batch_no:
            flash("批次号必填", "error")
        elif FruitBatch.query.filter_by(batch_no=batch_no).first():
            flash("批次号已存在，请检查", "error")
        elif quantity <= 0:
            flash("入库数量必须大于 0", "error")
        else:
            try:
                pick_date = datetime.strptime(pick_date_str, "%Y-%m-%d") if pick_date_str else None
                expire_date = datetime.strptime(expire_date_str, "%Y-%m-%d") if expire_date_str else None
            except ValueError:
                flash("日期格式错误（应为 YYYY-MM-DD）", "error")
            else:
                if pick_date and expire_date and expire_date <= pick_date:
                    flash("到期时间必须晚于采摘时间", "error")
                else:
                    batch = FruitBatch(
                        fruit_id=fruit.id, batch_no=batch_no, origin=origin,
                        pick_date=pick_date, expire_date=expire_date, stock=quantity,
                    )
                    fruit.stock = (fruit.stock or 0) + quantity
                    db.session.add(batch)
                    db.session.commit()
                    flash(f"「{fruit.name}」批次 {batch_no} 入库成功（+{quantity}）", "success")
                    return redirect(url_for("merchant.batches_list"))

    return render_template("merchant/batch_new.html", my_fruits=my_fruits)


# ============================================================
# UC4 库存预警 + UC4.1 库存不足 + UC4.2 临期 + UC11 补货建议
# ============================================================

@merchant_bp.route("/stock")
def stock_view():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    now = _now()
    fruits = Fruit.query.filter_by(merchant_id=mid).all()

    # 库存不足
    low_stock = []
    for f in fruits:
        stock = f.stock or 0
        if stock <= SAFETY_STOCK_DEFAULT:
            low_stock.append(f)

    # 临期/已过期批次
    expiring_batches = []
    expired_batches = []
    batches = FruitBatch.query.join(Fruit).filter(Fruit.merchant_id == mid).all()
    # FruitBatch 无 fruit 关系，预先查映射
    fruit_map = {f.id: f for f in
                 Fruit.query.filter(Fruit.id.in_(set(b.fruit_id for b in batches))).all()}
    for b in batches:
        fruit = fruit_map.get(b.fruit_id)
        if b.stock <= 0 or not b.expire_date:
            continue
        left_days = (b.expire_date - now).days
        item = {
            "batch": b, "left_days": left_days,
            "fruit_name": fruit.name if fruit else "-",
            "fruit_emoji": fruit.emoji if fruit else "🍎",
        }
        if left_days < 0:
            expired_batches.append(item)
        elif left_days <= EXPIRING_WARN_DAYS:
            expiring_batches.append(item)

    # 智能补货建议（FR-09）
    replenish = []
    for f in fruits:
        last_30_days_sales = _sales_sum(f.id, SALES_WINDOW_DAYS)
        avg_daily = last_30_days_sales / SALES_WINDOW_DAYS
        safety_stock = max(SAFETY_STOCK_DEFAULT, math.ceil(avg_daily * 2))
        stock = f.stock or 0
        suggested = max(0, math.ceil(avg_daily * (REPLENISH_CYCLE_DAYS + SAFETY_DAYS)) - stock)
        if avg_daily < 0.01 and stock >= safety_stock:
            level = "充足"
        elif stock <= safety_stock * 0.5:
            level = "紧急"
        elif stock <= safety_stock:
            level = "一般"
        else:
            level = "充足"
        replenish.append({
            "fruit": f, "last_30_days_sales": last_30_days_sales,
            "avg_daily": round(avg_daily, 1), "safety_stock": safety_stock,
            "current_stock": stock, "suggested": suggested, "level": level,
        })

    return render_template(
        "merchant/stock.html",
        low_stock=low_stock, expiring_batches=expiring_batches,
        expired_batches=expired_batches, replenish=replenish,
        safety_stock_default=SAFETY_STOCK_DEFAULT, expiring_warn_days=EXPIRING_WARN_DAYS,
        now=now,
    )


# ============================================================
# UC5 待发货订单 + UC9 超时预警（list 支持 tab 切换）
# ============================================================

@merchant_bp.route("/orders")
def orders_list():
    """商家端订单中心：按状态 tab 切换，支持全部/待发货/运输中/已完成/已取消/超时预警。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    tab = request.args.get("tab", "all")
    now = _now()

    base_q = Order.query.join(Fruit).filter(Fruit.merchant_id == mid)

    # tab 过滤
    if tab == "pending":
        q = base_q.filter(Order.status == "待发货")
    elif tab == "refunding":
        q = base_q.filter(Order.status == "退款中")
    elif tab == "shipping":
        q = base_q.filter(Order.status == "运输中")
    elif tab == "completed":
        q = base_q.filter(Order.status == "已完成")
    elif tab == "cancelled":
        q = base_q.filter(Order.status == "已取消")
    elif tab == "unpaid":
        q = base_q.filter(Order.status == "待支付")
    elif tab == "timeout":
        # 超时预警 = 待发货 + 等待时长 ≥ 48h
        pending_all = base_q.filter(Order.status == "待发货").order_by(Order.created_at.desc()).all()
        enriched_all = []
        for o in pending_all:
            wait_hours = (now - (o.paid_at or o.created_at)).total_seconds() / 3600
            if wait_hours >= SHIP_TIMEOUT_GENERAL_HOURS:
                level = "严重超时" if wait_hours >= SHIP_TIMEOUT_SEVERE_HOURS else "一般超时"
                enriched_all.append({"order": o, "wait_hours": round(wait_hours, 1), "level": level,
                                     "timeout_flag": True,
                                     "has_logistics": Logistics.query.filter_by(order_id=o.id).first() is not None})
        # 聚合 aftersale
        _attach_aftersale(enriched_all, mid)
        return render_template(
            "merchant/orders.html",
            orders=enriched_all, tab=tab,
            timeout_general_hours=SHIP_TIMEOUT_GENERAL_HOURS,
            timeout_severe_hours=SHIP_TIMEOUT_SEVERE_HOURS,
            batch_ship_max=BATCH_SHIP_MAX,
            status_counts=_count_statuses(mid, now),
        )
    else:
        q = base_q

    orders = q.order_by(Order.created_at.desc()).all()

    # 给每个订单统一挂 enrich 字段
    enriched = []
    for o in orders:
        e = {"order": o, "wait_hours": 0, "level": "-", "timeout_flag": False,
             "has_logistics": Logistics.query.filter_by(order_id=o.id).first() is not None}
        if o.status == "待发货":
            wait_hours = (now - (o.paid_at or o.created_at)).total_seconds() / 3600
            e["wait_hours"] = round(wait_hours, 1)
            if wait_hours >= SHIP_TIMEOUT_SEVERE_HOURS:
                e["level"] = "严重超时"
            elif wait_hours >= SHIP_TIMEOUT_GENERAL_HOURS:
                e["level"] = "一般超时"
            else:
                e["level"] = "正常"
        enriched.append(e)

    _attach_aftersale(enriched, mid)

    return render_template(
        "merchant/orders.html",
        orders=enriched, tab=tab,
        timeout_general_hours=SHIP_TIMEOUT_GENERAL_HOURS,
        timeout_severe_hours=SHIP_TIMEOUT_SEVERE_HOURS,
        batch_ship_max=BATCH_SHIP_MAX,
        status_counts=_count_statuses(mid, now),
    )


def _count_statuses(mid, now):
    """商家各状态订单计数（tab 上显示用）。"""
    base_q = Order.query.join(Fruit).filter(Fruit.merchant_id == mid)
    counts = {}
    for s in ["待支付", "待发货", "退款中", "运输中", "已完成", "已取消"]:
        counts[s] = base_q.filter(Order.status == s).count()
    # 超时 = 待发货且等待时长 ≥ 阈值
    pending_all = base_q.filter(Order.status == "待发货").all()
    timeout_cnt = 0
    for o in pending_all:
        wait_hours = (now - (o.paid_at or o.created_at)).total_seconds() / 3600
        if wait_hours >= SHIP_TIMEOUT_GENERAL_HOURS:
            timeout_cnt += 1
    counts["超时"] = timeout_cnt
    counts["全部"] = sum(counts[s] for s in ["待支付", "待发货", "退款中", "运输中", "已完成", "已取消"])
    return counts


def _attach_aftersale(enriched, mid):
    """给 enriched 列表每个 order 挂 _aftersale（该订单的售后记录，如存在）。"""
    if not enriched:
        return
    oids = [e["order"].id for e in enriched]
    rows = AfterSale.query.filter(AfterSale.order_id.in_(oids)).all()
    m = {r.order_id: r for r in rows}
    for e in enriched:
        e["aftersale"] = m.get(e["order"].id)


# ============================================================
# UC6 单笔发货 — GET 确认 / POST 执行
# ============================================================

@merchant_bp.route("/orders/<int:order_id>/ship", methods=["GET", "POST"])
def order_ship(order_id):
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    order = Order.query.join(Fruit).filter(
        Fruit.merchant_id == mid, Order.id == order_id, Order.status == "待发货"
    ).first()
    if not order:
        flash("订单不存在或不是待发货状态", "error")
        return redirect(url_for("merchant.orders_list", tab="pending"))

    # FIFO 批次列表：到期时间升序，再按采摘时间、批次 id
    fifo_batches = (FruitBatch.query
        .filter_by(fruit_id=order.fruit.id)
        .filter(FruitBatch.stock > 0)
        .order_by(FruitBatch.expire_date.asc(), FruitBatch.pick_date.asc(), FruitBatch.id.asc())
        .all())

    # 兜底：如果 Fruit.stock > 0 但 FruitBatch 没有任何记录，自动建一个默认批次
    # 防止商家漏录批次导致 FIFO 发货逻辑卡壳
    if not fifo_batches and (order.fruit.stock or 0) > 0:
        default = FruitBatch(
            fruit_id=order.fruit.id,
            batch_no=(order.fruit.name or "商品") + "-默认B001",
            origin=order.fruit.origin or order.fruit.category or "本地",
            pick_date=_now(),
            expire_date=_now() + timedelta(days=365),
            stock=order.fruit.stock,
        )
        db.session.add(default)
        db.session.commit()
        fifo_batches = [default]

    total_batch_stock = sum(b.stock for b in fifo_batches)

    if request.method == "POST":
        if total_batch_stock < order.quantity:
            flash(f"批次库存不足（可用 {total_batch_stock}，需 {order.quantity}），无法发货", "error")
            return redirect(url_for("merchant.order_ship", order_id=order.id))

        # 防重复发货：该订单已有物流单（待接单/运输中）则不允许再次发货
        if Logistics.query.filter_by(order_id=order.id).first() is not None:
            flash(f"订单 #{order.id} 已发货，请勿重复操作（等待物流接单）", "error")
            return redirect(url_for("merchant.orders_list", tab="pending"))

        courier = (request.form.get("courier") or "").strip() or None
        need = order.quantity
        for b in fifo_batches:
            if need <= 0:
                break
            take = min(b.stock, need)
            b.stock -= take
            need -= take

        order.paid_at = order.paid_at or _now()
        # 商家发货：订单保持「待发货」（语义 = 等待物流接单），
        # 物流单初始状态为「待发货」（= 待配送员接单），配送员留空由物流端接单后指派。
        # 订单状态流转：待发货 --物流接单--> 运输中 --用户确认收货--> 已完成
        logi = Logistics(order_id=order.id, status="待发货", courier=courier)
        db.session.add(logi)
        db.session.commit()
        flash(f"订单 #{order.id} 已发货 ✅，等待物流接单", "success")
        return redirect(url_for("merchant.orders_list", tab="pending"))

    return render_template(
        "merchant/order_ship.html",
        order=order, fifo_batches=fifo_batches,
        total_batch_stock=total_batch_stock,
        need_qty=order.quantity,
    )


# ============================================================
# UC13 批量发货（GET 确认页 / POST 执行）
# ============================================================

@merchant_bp.route("/orders/batch-ship", methods=["GET", "POST"])
def orders_batch_ship():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    # GET：批量发货确认页（与单笔发货页同款：订单信息 + FIFO 批次 + 配送员）
    if request.method == "GET":
        ids = []
        for x in (request.args.get("ids") or "").split(","):
            try:
                ids.append(int(x))
            except ValueError:
                pass
        if not ids:
            flash("请先勾选要批量发货的订单", "error")
            return redirect(url_for("merchant.orders_list", tab="pending"))
        if len(ids) > BATCH_SHIP_MAX:
            flash(f"单次批量发货不超过 {BATCH_SHIP_MAX} 笔", "error")
            return redirect(url_for("merchant.orders_list", tab="pending"))

        rows = (Order.query.join(Fruit)
                .filter(Fruit.merchant_id == mid, Order.id.in_(ids), Order.status == "待发货")
                .order_by(Order.id.asc()).all())
        entries = []
        for o in rows:
            fifo = (FruitBatch.query.filter_by(fruit_id=o.fruit_id)
                    .filter(FruitBatch.stock > 0)
                    .order_by(FruitBatch.expire_date.asc(),
                              FruitBatch.pick_date.asc(), FruitBatch.id.asc())
                    .all())
            total = sum(b.stock for b in fifo)
            entries.append({
                "order": o, "batches": fifo,
                "total": total, "ok": total >= o.quantity,
            })
        if not entries:
            flash("选中订单不存在或不是待发货状态", "error")
            return redirect(url_for("merchant.orders_list", tab="pending"))

        return render_template(
            "merchant/batch_ship.html",
            entries=entries,
            ids=[e["order"].id for e in entries],
            all_ok=all(e["ok"] for e in entries),
        )

    ids_raw = request.form.getlist("order_ids")
    ids = []
    for x in ids_raw:
        try:
            ids.append(int(x))
        except ValueError:
            pass

    if not ids:
        flash("请先勾选要批量发货的订单", "error")
        return redirect(url_for("merchant.orders_list", tab="pending"))
    if len(ids) > BATCH_SHIP_MAX:
        flash(f"单次批量发货不超过 {BATCH_SHIP_MAX} 笔", "error")
        return redirect(url_for("merchant.orders_list", tab="pending"))

    success = 0
    failed = []
    for oid in ids:
        order = Order.query.join(Fruit).filter(
            Fruit.merchant_id == mid, Order.id == oid, Order.status == "待发货"
        ).first()
        if not order:
            failed.append((oid, "订单不存在或状态不符"))
            continue

        # 防重复发货
        if Logistics.query.filter_by(order_id=order.id).first() is not None:
            failed.append((oid, "已发货，勿重复操作"))
            continue

        fifo_batches = (FruitBatch.query
            .filter_by(fruit_id=order.fruit.id)
            .filter(FruitBatch.stock > 0)
            .order_by(FruitBatch.expire_date.asc(), FruitBatch.pick_date.asc(), FruitBatch.id.asc())
            .all())
        total_batch_stock = sum(b.stock for b in fifo_batches)
        if total_batch_stock < order.quantity:
            failed.append((oid, f"批次库存不足（可用 {total_batch_stock}，需 {order.quantity}）"))
            continue

        need = order.quantity
        for b in fifo_batches:
            if need <= 0:
                break
            take = min(b.stock, need)
            b.stock -= take
            need -= take

        order.paid_at = order.paid_at or _now()
        courier = (request.form.get("courier") or "").strip() or None
        # 同上：商家发货保持订单「待发货」，物流单「待发货」= 待接单，配送员留空由物流端指派
        logi = Logistics(order_id=order.id, status="待发货", courier=courier)
        db.session.add(logi)
        success += 1

    db.session.commit()
    if success:
        flash(f"批量发货成功 {success} 笔", "success")
    if failed:
        flash(f"{len(failed)} 笔失败：" + "；".join(f"#{o} ({r})" for o, r in failed[:3]) +
              ("……" if len(failed) > 3 else ""), "error")
    return redirect(url_for("merchant.orders_list", tab="pending"))


# ============================================================
# UC7.3 查询售后申请（列表）
# ============================================================

@merchant_bp.route("/aftersale")
def aftersale_list():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    status = request.args.get("status", "全部")
    q = AfterSale.query.join(Order).join(Fruit).filter(Fruit.merchant_id == mid)
    if status != "全部":
        q = q.filter(AfterSale.status == status)
    records = q.order_by(AfterSale.created_at.desc()).all()

    submitted_disputes = {}
    for complaint in Complaint.query.filter_by(user_id=mid).filter(
        Complaint.content.like("【售后争议#%")
    ).order_by(Complaint.id.desc()).all():
        marker = complaint.content.split("】", 1)[0].removeprefix("【售后争议#")
        if marker.isdigit():
            after_sale_id = int(marker)
            entry = submitted_disputes.setdefault(after_sale_id, {
                "category": dispute_category(complaint.content),
                "status": complaint.status,
                "resolution": complaint.content.partition("【平台处理】")[2],
                "count": 0,
            })
            entry["count"] += 1

    status_counts = {}
    for s in ["待处理", "已同意", "已拒绝", "已完成"]:
        status_counts[s] = AfterSale.query.join(Order).join(Fruit).filter(
            Fruit.merchant_id == mid, AfterSale.status == s).count()

    return render_template(
        "merchant/aftersale.html",
        records=records, current_status=status, status_counts=status_counts,
        submitted_disputes=submitted_disputes,
    )


@merchant_bp.route("/aftersale/<int:as_id>/dispute", methods=["POST"])
def aftersale_dispute(as_id):
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))
    record = AfterSale.query.join(Order).join(Fruit).filter(AfterSale.id == as_id, Fruit.merchant_id == mid).first_or_404()
    if record.status not in ("已同意", "已拒绝", "已完成"):
        flash("售后尚未处理完成，暂不能提交平台投诉", "error")
        return redirect(url_for("merchant.aftersale_list"))
    try:
        submit_aftersale_dispute(
            mid, record.id, request.form.get("category"),
            request.form.get("details"), request.files.getlist("evidence_images"),
        )
        flash("平台投诉已提交，管理员将查看证据并处理", "success")
    except ValueError as exc:
        flash(str(exc), "error")
    except Exception:
        current_app.logger.exception("商家售后争议提交失败")
        flash("平台投诉提交失败，请稍后重试", "error")
    return redirect(url_for("merchant.aftersale_list"))


# ============================================================
# UC7.1 同意售后 / UC7.2 拒绝售后
# ============================================================

@merchant_bp.route("/aftersale/<int:as_id>/approve", methods=["POST"])
def aftersale_approve(as_id):
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    record = AfterSale.query.join(Order).join(Fruit).filter(
        Fruit.merchant_id == mid, AfterSale.id == as_id
    ).first()
    if not record:
        flash("售后申请不存在", "error")
        return redirect(url_for("merchant.aftersale_list"))
    if record.status != "待处理":
        flash("该售后申请已处理，不可重复操作", "error")
        return redirect(url_for("merchant.aftersale_list"))

    record.status = "已同意"

    # 退款通过：取消订单并回补商品库存
    # （「退款中」= 用户申请取消订单；「待发货」= 用户对未发货订单申请仅退款。
    #   两者下单时都已扣 Fruit.stock，尚未发货所以没有扣批次库存）
    order = record.order
    cancelled = False
    if order and order.status in ("退款中", "待发货"):
        order.status = "已取消"
        cancelled = True
        if order.fruit:
            order.fruit.stock = (order.fruit.stock or 0) + (order.quantity or 0)

    db.session.commit()
    if cancelled:
        flash(f"已同意售后申请 #{record.id}，订单 #{order.id} 已取消，库存已回补", "success")
    else:
        flash(f"已同意售后申请 #{record.id}", "success")
    return redirect(url_for("merchant.aftersale_list"))


@merchant_bp.route("/aftersale/<int:as_id>/reject", methods=["GET", "POST"])
def aftersale_reject(as_id):
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    record = AfterSale.query.join(Order).join(Fruit).filter(
        Fruit.merchant_id == mid, AfterSale.id == as_id
    ).first()
    if not record:
        flash("售后申请不存在", "error")
        return redirect(url_for("merchant.aftersale_list"))
    if record.status != "待处理":
        flash("该售后申请已处理", "error")
        return redirect(url_for("merchant.aftersale_list"))

    if request.method == "POST":
        reason = (request.form.get("reason") or "").strip()
        if not reason:
            flash("请填写拒绝理由", "error")
        else:
            record.status = "已拒绝"
            # 若订单因「退款中」被拒绝，恢复为「待发货」（用户取消申请被驳回）
            if record.order and record.order.status == "退款中":
                record.order.status = "待发货"
            # 复用 Message 表通知用户：AfterSale 无商家回复字段
            msg = Message(
                user_id=record.user_id,
                merchant_id=mid,
                fruit_id=record.order.fruit_id if record.order else None,
                sender_role="merchant",
                content=f"关于您的售后申请 #{record.id}（订单 #{record.order_id}），原因：{record.reason or '未填'}；商家拒绝理由：{reason}",
            )
            db.session.add(msg)
            db.session.commit()
            flash(f"已拒绝售后申请 #{record.id}，理由已通过私信通知用户", "success")
            return redirect(url_for("merchant.aftersale_list"))

    return render_template("merchant/aftersale_reject.html", record=record)


# ============================================================
# UC8 销售统计报表 + UC10 售后统计 + UC12 滞销 + UC14 复购
# ============================================================

def _date_range_from_request():
    """从请求取 start/end（YYYY-MM-DD），返回 (start_dt, end_dt)；空则 None。"""
    s = (request.args.get("start") or "").strip()
    e = (request.args.get("end") or "").strip()
    start_dt = end_dt = None
    try:
        if s:
            start_dt = datetime.strptime(s, "%Y-%m-%d")
        if e:
            end_dt = datetime.strptime(e, "%Y-%m-%d") + timedelta(days=1) - timedelta(seconds=1)
    except ValueError:
        pass
    return start_dt, end_dt, s, e


@merchant_bp.route("/report")
def report_sales():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    start_dt, end_dt, start_str, end_str = _date_range_from_request()
    q = Order.query.join(Fruit).filter(
        Fruit.merchant_id == mid,
        Order.status.in_(["运输中", "已完成"]),
    )
    if start_dt:
        q = q.filter((Order.paid_at >= start_dt) | (Order.created_at >= start_dt))
    if end_dt:
        q = q.filter((Order.paid_at <= end_dt) | (Order.created_at <= end_dt))

    all_orders = q.all()

    total_sales = sum(o.total_price or 0 for o in all_orders)
    total_qty = sum(o.quantity or 0 for o in all_orders)
    total_discount = sum(o.discount or 0 for o in all_orders)
    order_count = len(all_orders)
    seckill_count = sum(1 for o in all_orders if o.is_seckill)
    avg_price = round(total_sales / order_count, 2) if order_count else 0

    # 热销商品 Top5
    from collections import Counter
    fruit_sales = Counter()
    for o in all_orders:
        fruit_sales[o.fruit_id] += (o.quantity or 0)
    top5_ids = [fid for fid, _ in fruit_sales.most_common(5)]
    top5_fruits = Fruit.query.filter(Fruit.id.in_(top5_ids)).all() if top5_ids else []
    top5 = []
    for f in top5_fruits:
        top5.append({"fruit": f, "qty": fruit_sales[f.id]})
    top5.sort(key=lambda x: -x["qty"])

    # 品类占比：优先按大分类；若商品都填了同一个大分类（如都叫"水果"），
    # 则退化为按细分类展示，保证环形图有区分度
    cat_sales = {}
    for o in all_orders:
        cat = o.fruit.category if o.fruit else "其他"
        cat_sales[cat] = cat_sales.get(cat, 0) + (o.total_price or 0)
    sub_sales = {}
    for o in all_orders:
        sub = (o.fruit.sub_category if o.fruit else None) or "其他"
        sub_sales[sub] = sub_sales.get(sub, 0) + (o.total_price or 0)
    if len(cat_sales) <= 1 and len(sub_sales) > 1:
        cat_sales = sub_sales
        cat_dim = "细分类"
    else:
        cat_dim = "大分类"
    cat_list = sorted(cat_sales.items(), key=lambda x: -x[1])

    # ---- 图表数据 ----
    # 1) 每日销售趋势（折线图）：按支付/下单日期归集，最多展示最近 31 天
    day_sales = {}
    for o in all_orders:
        dt = o.paid_at or o.created_at
        if not dt:
            continue
        k = dt.date()
        day_sales[k] = day_sales.get(k, 0) + (o.total_price or 0)
    days = sorted(day_sales.items())
    if len(days) > 31:
        days = days[-31:]
    chart_max = max([v for _, v in days], default=0)
    chart_points = []          # [(x, y)]，SVG viewBox 0 0 100 40
    chart_labels = []          # [(x, 'MM-DD')]
    chart_area = ""
    if days:
        n = len(days)
        max_v = chart_max or 1
        for i, (d, v) in enumerate(days):
            x = 8 + i * (84 / (n - 1)) if n > 1 else 50
            y = 34 - (v / max_v) * 26
            chart_points.append((round(x, 2), round(y, 2)))
            chart_labels.append((round(x, 2), d.strftime("%m-%d")))
        chart_area = "8,36 " + " ".join("%s,%s" % p for p in chart_points) + \
                     " %s,36" % chart_points[-1][0]
    label_step = max(1, len(chart_labels) // 6)

    # 2) 品类销售额占比（环形图）
    palette = ["#ff7a45", "#36cfc9", "#597ef7", "#ffc53d",
               "#9254de", "#73d13d", "#ff85c0", "#8c8c8c"]
    donut = []
    offset = 0
    for i, (cat, val) in enumerate(cat_list):
        pct = (val / total_sales * 100) if total_sales else 0
        donut.append({
            "cat": cat, "val": val, "pct": pct,
            "color": palette[i % len(palette)],
            "dash": "%.2f %.2f" % (pct, 100 - pct),
            "offset": "%.2f" % (-offset),
        })
        offset += pct

    # 3) Top5 条形图比例基准
    top5_max = max([x["qty"] for x in top5], default=0)

    return render_template(
        "merchant/report.html",
        total_sales=total_sales, order_count=order_count, total_qty=total_qty,
        total_discount=total_discount, seckill_count=seckill_count,
        avg_price=avg_price, seckill_pct=(seckill_count / order_count * 100) if order_count else 0,
        top5=top5, cat_list=cat_list, cat_dim=cat_dim,
        chart_points=chart_points, chart_labels=chart_labels,
        chart_area=chart_area, chart_max=chart_max, label_step=label_step,
        donut=donut, top5_max=top5_max,
        start_str=start_str, end_str=end_str,
    )


@merchant_bp.route("/report/aftersale")
def report_aftersale():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    start_dt, end_dt, start_str, end_str = _date_range_from_request()

    q = AfterSale.query.join(Order).join(Fruit).filter(Fruit.merchant_id == mid)
    if start_dt:
        q = q.filter(AfterSale.created_at >= start_dt)
    if end_dt:
        q = q.filter(AfterSale.created_at <= end_dt)
    records = q.all()

    total = len(records)
    approved = sum(1 for r in records if r.status == "已同意")
    rejected = sum(1 for r in records if r.status == "已拒绝")
    completed = sum(1 for r in records if r.status == "已完成")
    pending = sum(1 for r in records if r.status == "待处理")

    # 退货率
    return_orders = Order.query.join(Fruit).filter(
        Fruit.merchant_id == mid, Order.status == "已完成"
    )
    if start_dt:
        return_orders = return_orders.filter(Order.paid_at >= start_dt)
    if end_dt:
        return_orders = return_orders.filter(Order.paid_at <= end_dt)
    completed_orders_count = return_orders.count()

    # 已完成售后关联订单
    if completed_orders_count > 0:
        completed_sale_ids = {r.order_id for r in records if r.status == "已完成"}
        return_rate = len(completed_sale_ids) / completed_orders_count * 100
    else:
        return_rate = 0

    # 原因 Top5
    from collections import Counter
    reasons = Counter()
    for r in records:
        if r.reason:
            reasons[r.reason] += 1
    top_reasons = reasons.most_common(5)

    # 涉及金额
    related_total = 0
    for r in records:
        if r.order and r.order.total_price:
            related_total += r.order.total_price

    return render_template(
        "merchant/report_aftersale.html",
        total=total, approved=approved, rejected=rejected, completed=completed, pending=pending,
        return_rate=round(return_rate, 2), completed_orders_count=completed_orders_count,
        top_reasons=top_reasons, related_total=related_total,
        start_str=start_str, end_str=end_str,
    )


@merchant_bp.route("/report/stagnant")
def report_stagnant():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    fruits = Fruit.query.filter_by(merchant_id=mid).all()
    stagnant = []
    for f in fruits:
        sales_30d = _sales_sum(f.id, SALES_WINDOW_DAYS)
        daily = sales_30d / SALES_WINDOW_DAYS
        stock = f.stock or 0
        turnover_days = stock / max(daily, 0.1) if daily > 0 else 999

        reason = None
        suggestion = None
        if turnover_days > STAGNANT_TURNOVER_DAYS:
            reason = f"周转天数 {round(turnover_days, 0)} 天 > {STAGNANT_TURNOVER_DAYS}"
            suggestion = "建议促销或下架"
        elif sales_30d <= STAGNANT_SALES_30D and stock >= STAGNANT_STOCK:
            reason = f"近 30 天销量 {sales_30d} ≤ {STAGNANT_SALES_30D} 且库存 {stock} ≥ {STAGNANT_STOCK}"
            suggestion = "建议暂停补货，清仓促销"

        if reason:
            stagnant.append({
                "fruit": f, "sales_30d": sales_30d, "stock": stock,
                "turnover_days": round(turnover_days, 0),
                "reason": reason, "suggestion": suggestion,
            })

    return render_template(
        "merchant/report_stagnant.html", stagnant=stagnant,
    )


@merchant_bp.route("/report/repurchase")
def report_repurchase():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    cutoff = _now() - timedelta(days=REPURCHASE_WINDOW_DAYS)
    # 该商家近 N 天已完成订单（运输中/已完成）
    orders = (Order.query.join(Fruit).filter(
        Fruit.merchant_id == mid,
        Order.status.in_(["运输中", "已完成"]),
    ).filter((Order.paid_at >= cutoff) | (Order.created_at >= cutoff)).all())

    # 按 user_id 聚合购买次数
    from collections import Counter, defaultdict
    buyer_count = Counter()
    buyer_fruits = defaultdict(set)
    for o in orders:
        buyer_count[o.user_id] += 1
        buyer_fruits[o.user_id].add(o.fruit_id)

    # 复购用户：≥ MIN 次
    repurchase_users = [(uid, cnt) for uid, cnt in buyer_count.items() if cnt >= REPURCHASE_MIN]
    repurchase_users.sort(key=lambda x: -x[1])

    # 按水果统计复购率：某水果的已购用户中，多少用户买过 ≥ 2 次同商家水果
    fruit_repurchase = []
    fruit_buyers = defaultdict(set)  # fruit_id -> set of user_id
    for o in orders:
        fruit_buyers[o.fruit_id].add(o.user_id)

    for fuid, buyers in fruit_buyers.items():
        f = Fruit.query.get(fuid)
        repeat_buyers = sum(1 for uid in buyers if buyer_count[uid] >= REPURCHASE_MIN)
        total_buyers = len(buyers)
        rate = repeat_buyers / total_buyers * 100 if total_buyers else 0
        fruit_repurchase.append({
            "fruit": f, "total_buyers": total_buyers, "repeat_buyers": repeat_buyers,
            "rate": round(rate, 1),
        })
    fruit_repurchase.sort(key=lambda x: -x["rate"])

    return render_template(
        "merchant/report_repurchase.html",
        repurchase_users=repurchase_users,
        fruit_repurchase=fruit_repurchase,
        repurchase_min=REPURCHASE_MIN, window_days=REPURCHASE_WINDOW_DAYS,
        buyer_count=buyer_count,
    )


# ============================================================
# 个人中心 — 参考用户端 profile.html
# ============================================================

@merchant_bp.route("/profile")
def profile():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    user = User.query.get(mid)
    if not user or user.role != "merchant":
        flash("账号不存在", "error")
        return redirect(url_for("auth.login"))

    # 经营概览派生指标（不落库）
    fruits_all = Fruit.query.filter_by(merchant_id=mid).all()
    fruit_count = len(fruits_all)
    on_sale_count = sum(1 for f in fruits_all if f.is_on_sale)

    order_count = (Order.query.join(Fruit)
        .filter(Fruit.merchant_id == mid, Order.status.in_(["待发货", "运输中", "已完成"]))
        .count())
    pending_order_count = (Order.query.join(Fruit)
        .filter(Fruit.merchant_id == mid, Order.status == "待发货").count())
    sales_total = (Order.query.join(Fruit)
        .filter(Fruit.merchant_id == mid, Order.status.in_(["运输中", "已完成"]))
        .with_entities(func.coalesce(func.sum(Order.total_price), 0)).scalar()) or 0
    pending_aftersale = (AfterSale.query.join(Order).join(Fruit)
        .filter(Fruit.merchant_id == mid, AfterSale.status == "待处理").count())

    return render_template(
        "merchant/profile.html", user=user,
        fruit_count=fruit_count, on_sale_count=on_sale_count,
        order_count=order_count, pending_order_count=pending_order_count,
        sales_total=sales_total, pending_aftersale=pending_aftersale,
    )


@merchant_bp.route("/profile/update", methods=["POST"])
def profile_update():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    user = User.query.get(mid)
    if not user:
        return redirect(url_for("merchant.profile"))

    nickname = (request.form.get("nickname") or "").strip()
    phone = (request.form.get("phone") or "").strip()
    gender = request.form.get("gender") or ""
    if nickname:
        user.nickname = nickname
        session["nickname"] = nickname
    user.phone = phone
    if gender in ("保密", "男", "女"):
        user.gender = gender
    db.session.commit()
    flash("基础资料已更新", "success")
    return redirect(url_for("merchant.profile"))


@merchant_bp.route("/profile/password", methods=["POST"])
def profile_password():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    user = User.query.get(mid)
    if not user:
        return redirect(url_for("merchant.profile"))

    from werkzeug.security import check_password_hash, generate_password_hash
    old_pwd = request.form.get("old_password") or ""
    new_pwd = request.form.get("new_password") or ""
    if not check_password_hash(user.password_hash, old_pwd):
        flash("原密码不正确", "error")
    elif len(new_pwd) < 6:
        flash("新密码至少 6 位", "error")
    else:
        user.password_hash = generate_password_hash(new_pwd)
        db.session.commit()
        flash("密码已修改，请重新登录", "success")
        return redirect(url_for("auth.logout"))
    return redirect(url_for("merchant.profile"))


# ============================================================
# 私信收件箱（商家端侧，使用 Message 表）
# 字段全用到：merchant_id / user_id / fruit_id / sender_role / content / created_at
# ============================================================

@merchant_bp.route("/chat")
def chat_list():
    """商家收件箱：按咨询用户聚合会话。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    my_msgs = (Message.query
               .filter_by(merchant_id=mid)
               .order_by(Message.created_at.desc()).all())

    sessions = {}
    for m in my_msgs:
        key = m.user_id
        if key not in sessions:
            user = User.query.get(m.user_id)
            fruit = Fruit.query.get(m.fruit_id) if m.fruit_id else None
            sessions[key] = {
                "user": user, "fruit": fruit, "last": m,
            }
    return render_template("merchant/chat_list.html", sessions=sessions.values())


@merchant_bp.route("/chat/<int:user_id>")
def chat_detail(user_id):
    """与某用户的对话窗口。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    target = User.query.get(user_id)
    if not target:
        flash("该用户不存在", "error")
        return redirect(url_for("merchant.chat_list"))

    msgs = (Message.query.filter_by(merchant_id=mid, user_id=user_id)
            .order_by(Message.created_at.asc()).all())

    # 头部显示关联咨询商品（取最新用户消息带的 fruit_id）
    related_fruit = None
    for m in reversed(msgs):
        if m.fruit_id and m.sender_role == "user":
            related_fruit = Fruit.query.get(m.fruit_id)
            break

    return render_template("merchant/chat.html",
                           target=target, msgs=msgs, related_fruit=related_fruit)


@merchant_bp.route("/chat/<int:user_id>/send", methods=["POST"])
def chat_send(user_id):
    """商家回复用户私信。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    content = (request.form.get("content") or "").strip()
    if not content:
        flash("消息不能为空", "error")
        return redirect(request.referrer or url_for("merchant.chat_list"))

    last = (Message.query.filter_by(merchant_id=mid, user_id=user_id)
            .order_by(Message.created_at.desc()).first())
    msg = Message(
        user_id=user_id,
        merchant_id=mid,
        fruit_id=last.fruit_id if last else None,
        sender_role="merchant",
        content=content,
    )
    db.session.add(msg)
    db.session.commit()
    return redirect(url_for("merchant.chat_detail", user_id=user_id))


# ============================================================
# 用户评价（Review 表，通过 Fruit.merchant_id 隔离）
# 字段全用到：rating / content / created_at / user_id / fruit_id / order_id
# ============================================================

@merchant_bp.route("/reviews")
def reviews():
    """本店水果的用户评价列表。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    reviews_q = (Review.query
                 .join(Fruit, Review.fruit_id == Fruit.id)
                 .filter(Fruit.merchant_id == mid)
                 .order_by(Review.created_at.desc()))

    cat = request.args.get("fruit_id", "")
    if cat.isdigit():
        reviews_q = reviews_q.filter(Review.fruit_id == int(cat))

    all_reviews = reviews_q.all()

    total = len(all_reviews)
    if total:
        avg_rating = sum(r.rating or 0 for r in all_reviews) / total
        rating_dist = {n: sum(1 for r in all_reviews if (r.rating or 0) == n) for n in [5, 4, 3, 2, 1]}
    else:
        avg_rating = 0
        rating_dist = {n: 0 for n in [5, 4, 3, 2, 1]}

    my_fruits = Fruit.query.filter_by(merchant_id=mid).order_by(Fruit.name).all()

    user_ids = {r.user_id for r in all_reviews}
    fruit_ids = {r.fruit_id for r in all_reviews}
    u_map = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()} if user_ids else {}
    f_map = {f.id: f for f in Fruit.query.filter(Fruit.id.in_(fruit_ids)).all()} if fruit_ids else {}
    for r in all_reviews:
        setattr(r, "_u", u_map.get(r.user_id))
        setattr(r, "_f", f_map.get(r.fruit_id))
        _split_review_content(r)

    return render_template(
        "merchant/reviews.html",
        reviews=all_reviews, my_fruits=my_fruits,
        avg_rating=round(avg_rating, 1), total=total, rating_dist=rating_dist,
        current_fruit_id=cat,
    )


# ============================================================
# 秒杀活动管理（SeckillActivity 表）
# 字段全用到：fruit_id / seckill_price / stock / total_stock / limit_per_user
#           / start_time / end_time / status
# ============================================================

@merchant_bp.route("/seckill")
def seckill_list():
    """本店关联水果的所有秒杀活动。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    activities = (SeckillActivity.query
                  .join(Fruit, SeckillActivity.fruit_id == Fruit.id)
                  .filter(Fruit.merchant_id == mid)
                  .order_by(SeckillActivity.id.desc()).all())

    for a in activities:
        now = datetime.now()
        if now < a.start_time:
            a._real_status = "未开始"
        elif now > a.end_time:
            a._real_status = "已结束"
        elif a.stock <= 0:
            a._real_status = "已售罄"
        else:
            a._real_status = "进行中"

    my_fruits = Fruit.query.filter_by(merchant_id=mid, is_on_sale=True).all()
    return render_template("merchant/seckill.html", activities=activities, my_fruits=my_fruits)


@merchant_bp.route("/seckill/new", methods=["GET", "POST"])
def seckill_new():
    """创建秒杀活动。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    my_fruits = Fruit.query.filter_by(merchant_id=mid, is_on_sale=True).all()
    if not my_fruits:
        flash("请先上架至少一个水果后再创建秒杀", "error")
        return redirect(url_for("merchant.fruits_list"))

    if request.method == "POST":
        try:
            fruit_id = int(request.form.get("fruit_id") or 0)
            seckill_price = float(request.form.get("seckill_price") or 0)
            total_stock = int(request.form.get("total_stock") or 0)
            limit_per_user = int(request.form.get("limit_per_user") or 1)
        except ValueError:
            flash("数据格式错误", "error")
            return redirect(request.url)

        start_str = (request.form.get("start_time") or "").strip()
        end_str = (request.form.get("end_time") or "").strip()

        fruit = Fruit.query.filter_by(id=fruit_id, merchant_id=mid).first()
        if not fruit:
            flash("请选择有效水果", "error")
        elif seckill_price <= 0 or seckill_price >= (fruit.price or 0):
            flash(f"秒杀价必须大于 0 且低于原价 ¥{fruit.price}", "error")
        elif total_stock <= 0 or total_stock > (fruit.stock or 0):
            flash(f"秒杀库存必须在 1 ~ 水果总库存 {fruit.stock} 之间", "error")
        else:
            try:
                start_time = _parse_dt(start_str)
                end_time = _parse_dt(end_str)
            except ValueError:
                flash("时间格式应为 YYYY-MM-DD HH:MM", "error")
            else:
                if end_time <= start_time:
                    flash("结束时间必须晚于开始时间", "error")
                else:
                    act = SeckillActivity(
                        fruit_id=fruit.id,
                        seckill_price=seckill_price,
                        stock=total_stock,
                        total_stock=total_stock,
                        limit_per_user=limit_per_user,
                        start_time=start_time,
                        end_time=end_time,
                        status="未开始",
                    )
                    db.session.add(act)
                    db.session.commit()
                    flash("秒杀活动已创建", "success")
                    return redirect(url_for("merchant.seckill_list"))

    return render_template("merchant/seckill_edit.html", activity=None, my_fruits=my_fruits)


@merchant_bp.route("/seckill/<int:activity_id>/edit", methods=["GET", "POST"])
def seckill_edit(activity_id):
    """编辑秒杀活动。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    activity = (SeckillActivity.query.join(Fruit)
                .filter(Fruit.merchant_id == mid, SeckillActivity.id == activity_id)
                .first())
    if not activity:
        flash("秒杀活动不存在", "error")
        return redirect(url_for("merchant.seckill_list"))

    my_fruits = Fruit.query.filter_by(merchant_id=mid, is_on_sale=True).all()

    if request.method == "POST":
        try:
            seckill_price = float(request.form.get("seckill_price") or 0)
            limit_per_user = int(request.form.get("limit_per_user") or 1)
        except ValueError:
            flash("数据格式错误", "error")
            return redirect(request.url)

        start_str = (request.form.get("start_time") or "").strip()
        end_str = (request.form.get("end_time") or "").strip()

        if seckill_price <= 0:
            flash("秒杀价必须大于 0", "error")
        else:
            try:
                start_time = _parse_dt(start_str)
                end_time = _parse_dt(end_str)
            except ValueError:
                flash("时间格式应为 YYYY-MM-DD HH:MM", "error")
            else:
                activity.seckill_price = seckill_price
                activity.limit_per_user = limit_per_user
                activity.start_time = start_time
                activity.end_time = end_time
                db.session.commit()
                flash("秒杀活动已更新", "success")
                return redirect(url_for("merchant.seckill_list"))

    return render_template("merchant/seckill_edit.html", activity=activity, my_fruits=my_fruits)


@merchant_bp.route("/seckill/<int:activity_id>/toggle", methods=["POST"])
def seckill_toggle(activity_id):
    """下架/重新上架秒杀活动。"""
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    activity = (SeckillActivity.query.join(Fruit)
                .filter(Fruit.merchant_id == mid, SeckillActivity.id == activity_id)
                .first())
    if not activity:
        flash("秒杀活动不存在", "error")
        return redirect(url_for("merchant.seckill_list"))

    if activity.status in ("进行中", "未开始"):
        activity.status = "已结束"
        flash("秒杀活动已下架", "success")
    elif activity.status == "已结束":
        activity.status = "未开始"
        if activity.stock == 0 and activity.total_stock > 0:
            activity.stock = activity.total_stock
        flash("秒杀活动已重新上架", "success")
    db.session.commit()
    return redirect(url_for("merchant.seckill_list"))
