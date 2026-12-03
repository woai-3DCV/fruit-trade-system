"""商家端路由（B 负责）。

模块：商品管理、批次入库、库存预警（含智能补货建议）、待发货订单（含超时预警）、
      单笔/批量发货、售后审核、销售报表（含售后统计、滞销分析、复购分析）。

只能在 app/merchant/ 和 templates/merchant/ 下写代码。
app/__init__.py 和 app/models.py 是共享文件，不能修改。
所有样式引用 static/style.css，不要自己写配色/按钮样式。
"""
from flask import Blueprint, render_template, request, redirect, url_for, session, flash
from datetime import datetime, timedelta, date
from sqlalchemy import func
import math

from app.models import (
    db, User, Fruit, FruitBatch, Order, AfterSale, Logistics, Message,
    Review, SeckillActivity,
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
    mid = session.get("user_id")
    if mid is None or session.get("role") != "merchant":
        return None
    return mid


def _require_merchant():
    """未登录或非商家身份时 flash 并返回 None，否则返回商家 user_id。"""
    mid = _merchant_id()
    if mid is None:
        flash("请先登录商家账号", "error")
        return None
    return mid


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

    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        category = (request.form.get("category") or "").strip()
        sub_category = (request.form.get("sub_category") or "").strip()
        emoji = (request.form.get("emoji") or "🍎").strip()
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
                emoji=emoji, origin=origin, price=price, stock=stock,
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
def orders_pending():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    tab = request.args.get("tab", "pending")  # pending = 全部待发货, timeout = 只看超时
    now = _now()

    orders = (Order.query.join(Fruit).filter(
        Fruit.merchant_id == mid, Order.status == "待发货"
    ).order_by(Order.created_at.desc()).all())

    # 给每单计算等待时长与超时等级
    enriched = []
    for o in orders:
        wait_hours = (now - (o.paid_at or o.created_at)).total_seconds() / 3600
        level = "正常"
        if wait_hours >= SHIP_TIMEOUT_SEVERE_HOURS:
            level = "严重超时"
        elif wait_hours >= SHIP_TIMEOUT_GENERAL_HOURS:
            level = "一般超时"
        enriched.append({"order": o, "wait_hours": round(wait_hours, 1), "level": level})

    # 超时时：只保留一般/严重超时时
    if tab == "timeout":
        enriched = [e for e in enriched if e["level"] != "正常"]

    return render_template(
        "merchant/orders.html",
        orders=enriched, tab=tab,
        timeout_general_hours=SHIP_TIMEOUT_GENERAL_HOURS,
        timeout_severe_hours=SHIP_TIMEOUT_SEVERE_HOURS,
        batch_ship_max=BATCH_SHIP_MAX,
    )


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
        return redirect(url_for("merchant.orders_pending"))

    # FIFO 批次列表：到期时间升序，再按采摘时间、批次 id
    fifo_batches = (FruitBatch.query
        .filter_by(fruit_id=order.fruit.id)
        .filter(FruitBatch.stock > 0)
        .order_by(FruitBatch.expire_date.asc(), FruitBatch.pick_date.asc(), FruitBatch.id.asc())
        .all())
    total_batch_stock = sum(b.stock for b in fifo_batches)

    if request.method == "POST":
        if total_batch_stock < order.quantity:
            flash(f"批次库存不足（可用 {total_batch_stock}，需 {order.quantity}），无法发货", "error")
            return redirect(url_for("merchant.order_ship", order_id=order.id))

        courier = (request.form.get("courier") or "配送员").strip()
        need = order.quantity
        for b in fifo_batches:
            if need <= 0:
                break
            take = min(b.stock, need)
            b.stock -= take
            need -= take

        order.status = "运输中"
        order.paid_at = order.paid_at or _now()
        logi = Logistics(order_id=order.id, status="待发货", courier=courier)
        db.session.add(logi)
        db.session.commit()
        flash(f"订单 #{order.id} 已发货 ✅", "success")
        return redirect(url_for("merchant.orders_pending"))

    return render_template(
        "merchant/order_ship.html",
        order=order, fifo_batches=fifo_batches,
        total_batch_stock=total_batch_stock,
        need_qty=order.quantity,
    )


# ============================================================
# UC13 批量发货（POST）
# ============================================================

@merchant_bp.route("/orders/batch-ship", methods=["POST"])
def orders_batch_ship():
    mid = _require_merchant()
    if mid is None:
        return redirect(url_for("auth.login"))

    ids_raw = request.form.getlist("order_ids")
    ids = []
    for x in ids_raw:
        try:
            ids.append(int(x))
        except ValueError:
            pass

    if not ids:
        flash("请先勾选要批量发货的订单", "error")
        return redirect(url_for("merchant.orders_pending"))
    if len(ids) > BATCH_SHIP_MAX:
        flash(f"单次批量发货不超过 {BATCH_SHIP_MAX} 笔", "error")
        return redirect(url_for("merchant.orders_pending"))

    success = 0
    failed = []
    for oid in ids:
        order = Order.query.join(Fruit).filter(
            Fruit.merchant_id == mid, Order.id == oid, Order.status == "待发货"
        ).first()
        if not order:
            failed.append((oid, "订单不存在或状态不符"))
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

        order.status = "运输中"
        order.paid_at = order.paid_at or _now()
        courier = request.form.get("courier") or "批量配送员"
        logi = Logistics(order_id=order.id, status="待发货", courier=courier)
        db.session.add(logi)
        success += 1

    db.session.commit()
    if success:
        flash(f"批量发货成功 {success} 笔", "success")
    if failed:
        flash(f"{len(failed)} 笔失败：" + "；".join(f"#{o} ({r})" for o, r in failed[:3]) +
              ("……" if len(failed) > 3 else ""), "error")
    return redirect(url_for("merchant.orders_pending"))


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

    status_counts = {}
    for s in ["待处理", "已同意", "已拒绝", "已完成"]:
        status_counts[s] = AfterSale.query.join(Order).join(Fruit).filter(
            Fruit.merchant_id == mid, AfterSale.status == s).count()

    return render_template(
        "merchant/aftersale.html",
        records=records, current_status=status, status_counts=status_counts,
    )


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
    db.session.commit()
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

    # 品类占比
    cat_sales = {}
    for o in all_orders:
        cat = o.fruit.category if o.fruit else "其他"
        cat_sales[cat] = cat_sales.get(cat, 0) + (o.total_price or 0)
    cat_list = sorted(cat_sales.items(), key=lambda x: -x[1])

    return render_template(
        "merchant/report.html",
        total_sales=total_sales, order_count=order_count, total_qty=total_qty,
        total_discount=total_discount, seckill_count=seckill_count,
        avg_price=avg_price, seckill_pct=(seckill_count / order_count * 100) if order_count else 0,
        top5=top5, cat_list=cat_list,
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
    return render_template("merchant/chat.html", target=target, msgs=msgs)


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
