# 反重力批量问答

把 QQ 群的问题汇总成报告，也可以按北京时间区间整理已有的群聊天。报告由登录后的 Google Antigravity 桌面客户端设计和制作，再由 AstrBot 发回原群。

## 安装

1. 在 AstrBot 的插件页面选择「安装插件」，上传本项目的版本 ZIP。升级时也使用完整版本包。插件安装目录与 SQLite、归档目录独立，升级时保留插件数据。
2. 在插件设置添加 QQ 群并填写平台实例 ID。每个群分别配置收集周期、数量上限和多行「报告制作提示词」。
3. 用 `python -c "import secrets; print(secrets.token_urlsafe(36))"` 生成两次随机密钥，分别填写工作器密钥和管理页密钥，再打开启用开关。管理页以回环地址提供服务，默认端口 8768。
4. 将同版本的完整插件文件夹留在运行反重力的机器上，运行下面的命令注册 Sidecar。终端会提示输入工作器密钥。反重力桌面端须已登录，注册后可一直保持后台运行。

```powershell
python astrbot_plugin_antigravity_batch/tools/setup_sidecar.py install --runtime ./antigravity-runtime --bridge http://127.0.0.1:18768
```

分机部署时，将远端 8768 转发到本机 18768。跨机部署依赖现有内网连接，下面是测试命令。将用户名和服务器地址替换为你的 SSH 登录信息。将用户名和服务器地址替换为你的 SSH 登录信息。

```powershell
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:18768:127.0.0.1:8768 <user>@<server>
```

长期使用时可用已有的常驻私有网络通道提供同样的本地转发。同机部署时把 Sidecar 地址直接设为 `http://127.0.0.1:8768`。

## 使用

- 群成员可发送 `提问：你的问题` 或 `/agsubmit 你的问题`。到达本群的时限或问题数量后自动排队。
- `/agbatch status` 查看本群的待处理数量和最新状态。管理员可用 `/agbatch run` 将本群现有问题立即排队。
- `/agbatch history 2026-11-30T13:35 2026-11-30T13:39` 读取当前授权群在指定区间的聊天内容，时间包含开始，不含结束。QQ 历史取决于机器人账号的实际可见记录。
- 打开转发后的本地管理页 `http://127.0.0.1:18768/`，输入管理页密钥。可按群提交历史区间、暂停或恢复任务、查看每批的状态、下载报告，以及核对未确认的群文件投递。
- 后台任务串行执行。报告默认保留 30 天。超时和投递无法确认时保留任务信息，便于核对。

工作器暂停时可以在管理页检查「等待反重力连接」状态。若反重力要求额外权限，查看其专用项目对话。即使更换报告提示词，日常任务也不需要给桌面代理开放终端命令。

## 依赖与兼容

AstrBot 需支持 `Context.get_platform_inst`、`StarTools.get_data_dir` 和 `template_list` 配置。QQ 端为 aiocqhttp，且 OneBot 实现须提供 `get_group_msg_history`、`upload_group_file` 和 `get_group_root_files`。NapCat 与 AstrBot 须能读到同一份报告文件，当前同机部署满足这一点。

工作器需要 Python 3.10 或更新版本、支持 Sidecars 的 Antigravity 桌面版和已登录会话。工作器只使用 Python 标准库，AstrBot 端使用 aiohttp。

开发阶段的真实 Windows 客户端测试和模拟 QQ 交付见 [测试记录](TESTING.md)。
