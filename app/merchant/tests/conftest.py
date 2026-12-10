"""商家端 pytest 夹具（B 负责，测试由组长统一编写）。

不启动 create_app()，自建最小 Flask 应用 + 内存 SQLite，
只注册 auth 与 merchant 蓝图，保证不写真实数据。

运行方式（项目根目录）：
    python -m pytest app/merchant/tests -v
"""
import os
import sys
from datetime import datetime, timedelta

import pytest
from flask import Flask
from werkzeug.security import generate_password_hash

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.models import db, User, Fruit, FruitBatch, Order, AfterSale  # noqa: E402

_BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


@pytest.fixture
def app():
    application = Flask(
        __name__,
        template_folder=os.path.join(_BASE_DIR, "templates"),
        static_folder=os.path.join(_BASE_DIR, "static"),
    )
    application.config.update(
        SECRET_KEY="merchant-test-secret",
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        TESTING=True,
    )
    db.init_app(application)

    from app.auth import auth_bp
    from app.merchant.routes import merchant_bp

    application.register_blueprint(auth_bp)
    application.register_blueprint(merchant_bp)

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
    """商家 + 普通用户。"""
    with app.app_context():
        m = User(username="merchant", password_hash=generate_password_hash("123456"),
                 role="merchant", nickname="测试商家")
        u = User(username="user", password_hash=generate_password_hash("123456"),
                 role="user", nickname="测试用户")
        db.session.add_all([m, u])
        db.session.commit()
        return {"merchant_id": m.id, "user_id": u.id}


def login(client, user_id, role="merchant"):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = role
        sess["role"] = role
        sess["nickname"] = "测试商家"
    return client
