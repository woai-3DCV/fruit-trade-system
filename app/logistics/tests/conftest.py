"""物流端 pytest 夹具（D 负责，全部位于 app/logistics/tests 内）。

不启动 create_app()（那会连真实 fruit.db 并启动秒杀线程），
这里自建一个最小 Flask 应用 + 内存 SQLite，只注册 auth 与 logistics 蓝图，
保证测试不写任何真实数据、不影响其他端。
"""
import os
import sys
from datetime import datetime, timedelta

import pytest
from flask import Flask

# 让 `pytest app/logistics/tests` 在任意工作目录下都能 import app 包
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.models import db, Fruit, Logistics, Order, TemperatureLog, User  # noqa: E402


@pytest.fixture
def app():
    """内存库应用：只注册认证蓝图与物流蓝图。"""
    application = Flask(__name__)
    application.config.update(
        SECRET_KEY="logistics-test-secret",
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        TESTING=True,
    )
    db.init_app(application)

    from app.auth import auth_bp
    from app.logistics.routes import logistics_bp

    application.register_blueprint(auth_bp)
    application.register_blueprint(logistics_bp)

    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def sample(app):
    """三条配送任务：待发货 / 运输中（含一条 12℃ 越限温度）/ 已完成。"""
    with app.app_context():
        logistics_user = User(username="logistics", password_hash="x", role="logistics")
        normal_user = User(username="user", password_hash="x", role="user")
        merchant_user = User(username="merchant", password_hash="x", role="merchant")
        admin_user = User(username="admin", password_hash="x", role="admin")
        db.session.add_all([logistics_user, normal_user, merchant_user, admin_user])
        db.session.commit()

        fruit = Fruit(name="红富士苹果", price=9.9, stock=100,
                      merchant_id=merchant_user.id, is_on_sale=True)
        db.session.add(fruit)
        db.session.commit()

        now = datetime.now()
        order_pending = Order(user_id=normal_user.id, fruit_id=fruit.id, quantity=2,
                              total_price=19.8, status="待发货", address="杭州市余杭区文一西路 1 号",
                              created_at=now)
        order_shipping = Order(user_id=normal_user.id, fruit_id=fruit.id, quantity=1,
                               total_price=9.9, status="运输中", address="上海市浦东新区世纪大道 2 号",
                               created_at=now - timedelta(hours=60))
        order_done = Order(user_id=normal_user.id, fruit_id=fruit.id, quantity=3,
                           total_price=29.7, status="已完成", address="北京市朝阳区建国路 3 号",
                           created_at=now - timedelta(hours=5))
        db.session.add_all([order_pending, order_shipping, order_done])
        db.session.commit()

        task_pending = Logistics(order_id=order_pending.id, status="待发货")
        task_shipping = Logistics(order_id=order_shipping.id, status="运输中",
                                  courier="张三", current_location="杭州中转站")
        task_done = Logistics(order_id=order_done.id, status="已完成",
                              courier="李四", current_location="北京朝阳营业点")
        db.session.add_all([task_pending, task_shipping, task_done])
        db.session.commit()

        # 越限温度：用于验证"高温预警实时计算、不落库"
        db.session.add(TemperatureLog(logistics_id=task_shipping.id, temperature=12.0))
        db.session.commit()

        return {
            "logistics_user_id": logistics_user.id,
            "order_pending_id": order_pending.id,
            "order_shipping_id": order_shipping.id,
            "order_done_id": order_done.id,
            "task_pending": task_pending.id,
            "task_shipping": task_shipping.id,
            "task_done": task_done.id,
        }


# ============================================================
# 断言辅助：只在 app_context 内读取，避免 detached 实例
# ============================================================
def task_snapshot(app, logistics_id):
    """当前 Logistics 状态快照。"""
    with app.app_context():
        task = db.session.get(Logistics, logistics_id)
        return {
            "status": task.status,
            "courier": task.courier,
            "location": task.current_location,
        }


def order_snapshot(app, order_id):
    """当前 Order 状态快照（物流端默认不写，用于反向断言）。"""
    with app.app_context():
        order = db.session.get(Order, order_id)
        return {"status": order.status, "completed_at": order.completed_at}


def temperature_count(app, logistics_id):
    with app.app_context():
        return TemperatureLog.query.filter_by(logistics_id=logistics_id).count()


def login(client, role="logistics"):
    """直接写 session，免去密码校验。"""
    with client.session_transaction() as sess:
        sess["user_id"] = 1
        sess["username"] = role
        sess["role"] = role
        sess["nickname"] = "物流配送"
    return client
