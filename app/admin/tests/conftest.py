"""平台管理端 pytest 夹具（C 负责功能，测试由组长统一编写）。

不启动 create_app()，自建最小 Flask 应用 + 内存 SQLite，
只注册 auth 与 admin 蓝图，保证不写真实数据。

运行方式（项目根目录）：
    python -m pytest app/admin/tests -v
"""
import os
import sys

import pytest
from flask import Flask
from werkzeug.security import generate_password_hash

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.models import db, User, MerchantQualification, Complaint  # noqa: E402

_BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


@pytest.fixture
def app():
    application = Flask(
        __name__,
        template_folder=os.path.join(_BASE_DIR, "templates"),
        static_folder=os.path.join(_BASE_DIR, "static"),
    )
    application.config.update(
        SECRET_KEY="admin-test-secret",
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        TESTING=True,
    )
    db.init_app(application)

    from app.auth import auth_bp
    from app.admin.routes import admin_bp

    application.register_blueprint(auth_bp)
    application.register_blueprint(admin_bp)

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
    """管理员 + 普通用户 + 商家。"""
    with app.app_context():
        admin = User(username="admin", password_hash=generate_password_hash("admin123"),
                     role="admin", nickname="平台管理员")
        u = User(username="user", password_hash=generate_password_hash("123456"),
                 role="user", nickname="普通用户")
        m = User(username="merchant", password_hash=generate_password_hash("123456"),
                 role="merchant", nickname="商家")
        db.session.add_all([admin, u, m])
        db.session.commit()
        return {"admin_id": admin.id, "user_id": u.id, "merchant_id": m.id}


def login(client, user_id, role="admin"):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["username"] = role
        sess["role"] = role
        sess["nickname"] = "平台管理员"
    return client
