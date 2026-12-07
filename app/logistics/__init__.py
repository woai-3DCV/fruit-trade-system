"""物流端（D 负责）辅助模块包。

说明（V2 1.1 / 2.2）：
  - 本包是 D 唯一可改范围，其他目录只允许 import 读取。
  - 不新增数据库表，只使用 models.py 已有的 Logistics / TemperatureLog / Order / User。
  - 物流端不创建 Logistics 记录（由商家端外部生成），只做查询与更新。
  - 页面统一用 render_template_string 内联渲染，不新增/修改 templates 下任何文件。
"""
