"""数据修复脚本：把现有商品归属到 merchant 账号，打通四端联动。

背景：开发用户端时留下的数据库里，17 个商品的 merchant_id 都是 None（空），
导致商家端按 Fruit.merchant_id 过滤时全部为 0（待发货订单、商品、库存都看不到）。

本脚本做最小必要修复：
1. 把全部商品归属到 merchant 账号（id=2），并补 merchant 的 nickname；
2. 仅此而已，不新增订单/物流/资质等测试数据（这些留给后续联调时统一造）。

可单独运行：
    python fix_merchant_data.py
也可被 setup.py 调用：
    from fix_merchant_data import fix
    fix()
"""
import sys
import io

from app import create_app
from app.models import db, User, Fruit


def fix():
    app = create_app()
    with app.app_context():
        merchant = User.query.filter_by(username="merchant").first()
        if merchant is None:
            print("❌ 未找到 merchant 账号，先确认种子数据已初始化")
            raise SystemExit(1)

        # 1. 补 merchant 昵称
        if not merchant.nickname:
            merchant.nickname = "鲜果优选"
            print(f"✅ 已补 merchant 昵称: {merchant.nickname}")

        # 2. 把无主商品归属到 merchant
        orphan = Fruit.query.filter((Fruit.merchant_id.is_(None)) | (Fruit.merchant_id == 0)).all()
        for f in orphan:
            f.merchant_id = merchant.id
        db.session.commit()
        print(f"✅ 已将 {len(orphan)} 个无主商品归属到 merchant(id={merchant.id})")

        # 验证
        owned = Fruit.query.filter_by(merchant_id=merchant.id).count()
        total = Fruit.query.count()
        print(f"✅ 验证：{owned}/{total} 个商品已归属 merchant")


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    fix()
