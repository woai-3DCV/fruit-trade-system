"""一键初始化脚本 —— 建库 + 4 个测试账号 + 演示数据 + 秒杀活动 + 商品归属。

首次 clone 项目后，在项目根目录执行一次即可：

    python setup.py

会依次完成：
    1. 建表（SQLite 数据库 instance/fruit.db）
    2. 创建 4 个身份账号（user / merchant / admin / logistics）
    3. 造 17 个水果、2 个秒杀活动
    4. 生成 6 个覆盖三种状态的秒杀活动
    5. 给商品归属商家账号（四端联动必需）

之后直接 `python run.py` 启动即可看到完整数据。
"""
import subprocess
import sys


def run_step(title, script):
    print("\n" + "=" * 50)
    print(f"  {title}")
    print("=" * 50)
    # 用当前解释器执行子脚本，隔离各脚本的输出包装，避免 stdout 冲突
    result = subprocess.run([sys.executable, script])
    if result.returncode != 0:
        print(f"❌ 步骤失败：{script}（退出码 {result.returncode}）")
        sys.exit(result.returncode)


def main():
    print("=" * 50)
    print("  水果交易系统 · 一键初始化")
    print("=" * 50)

    run_step("[1/4] 建库 + 创建测试账号", "init_db.py")
    run_step("[2/4] 生成水果与基础秒杀数据", "seed_data.py")
    run_step("[3/4] 生成多状态秒杀活动", "seed_seckill.py")
    run_step("[4/4] 商品归属商家账号", "fix_merchant_data.py")

    print("\n" + "=" * 50)
    print("  初始化完成！")
    print("  启动：python run.py")
    print("  访问：http://127.0.0.1:5000")
    print("  测试账号：user/123456  merchant/123456")
    print("            admin/admin123  logistics/123456")
    print("=" * 50)


if __name__ == "__main__":
    main()
