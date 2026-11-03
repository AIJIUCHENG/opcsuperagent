# 参与贡献

- 只用 Python 标准库；新功能先看 `docs/` 里对应章节的设计，改了设计同步改文档。
- 每个能力都要有验收测试：`python -m opcsuperagent test`（或 `python -m unittest discover tests`）全部通过再提交。
- 新增配置项：在 `config.py` 的 `DEFAULTS` 加默认值，在 `wizard.py` 加一问，在 `docs/08-setup.md` 的表里加一行。
- 安全相关：口令、cookie、个人数据不要写进日志、测试或文档；必须本人做的事（登录、验证码、付款）只能交给人，不能绕过。
