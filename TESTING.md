# 验证记录

在 Windows 上从项目外层运行 `python -m unittest discover -s astrbot_plugin_antigravity_batch/tests -v`。验证时间边界、群隔离、批次去重、忙时接收、重启恢复、超时、报告结构、备用 ZIP、上传凭据及权限、重复回调和管理页资源。

使用 Antigravity 桌面版官方 Sidecar 和模拟 QQ 适配器实测两批。先整理模拟群聊，再回答两道模拟题。两个 Word 均通过格式和内容校验，模拟 QQ 接收方收到两份独立报告。

用无界面 Edge 测试桌面和手机布局，以及管理页鉴权、暂停、恢复、历史区间表单。实际 QQ 历史回溯和群文件交付需在目标服务器上安装后验收。
