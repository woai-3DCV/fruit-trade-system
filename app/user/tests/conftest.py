"""用户端 pytest 夹具（组长负责，全部位于 app/user/tests 内）。

不启动 create_app()（那会连真实 fruit.db 并启动秒杀异步消费线程），
这里自建一个最小 Flask 应用 + 内存 SQLite，只注册 auth 与 user 蓝图，
保证测试不写任何真实数据、不影响其他端。

运行方式（项目根目录）：
    python -m pytest app/user/tests -v
"""
import os
import sys
from datetime import datetime, timedelta

import pytest
from flask import Flask
from werkzeug.security import generate_password_hash

# 让 `pytest app/user/tests` 在任意工作目录下都能 import app 包
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.models import db, User, Fruit, Address  # noqa: E402


_BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


@pytest.fixture
def app():
    """内存库应用：只注册认证蓝图与用户蓝图。"""
    application = Flask(
        __name__,
        template_folder=os.path.join(_BASE_DIR, "templates"),
        static_folder=os.path.join(_BASE_DIR, "static"),
    )
    application.config.update(
        SECRET_KEY="user-test-secret",
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        TESTING=True,
    )
    db.init_app(application)

    from app.auth import auth_bp
    from app.user.routes import user_bp

    application.register_blueprint(auth_bp)
    application.register_blueprint(user_bp)

    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def users(app):
    """创建普通用户 + 商家账号，返回其 id。"""
    with app.app_context():
        u = User(username="user", password_hash=generate_password_hash("123456"),
                 role="user", nickname="测试用户")
        m = User(username="merchant", password_hash=generate_password_hash("123456"),
                 role="merchant", nickname="测试商家")
        db.session.add_all([u, m])
        db.session.commit()
        return {"user_id": u.id, "merchant_id": m.id}


@pytest.fixture
def fruit(app, users):
    """一个在售商品（归属商家）。"""
    with app.app_context():
        f = Fruit(name="红富士苹果", category="水果", sub_category="苹果", emoji="🍎",
                  price=9.9, origin="山东烟台", stock=100, merchant_id=users["merchant_id"],
                  is_on_sale=True)
        db.session.add(f)
        db.session.commit()
        return f.id


def login(client, user_id=1, role="user"):
    """直接写 session，免去密码校验。"""
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = role
        sess["role"] = role
        sess["nickname"] = "测试用户"
    return client
