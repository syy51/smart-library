# Smart Library · 智慧图书馆

Flask + SQLite + 微信小程序的多端图书借阅管理系统。最初用于数据库应用开发课程实验。

> 当前为 V4.0.1 开源准备版。原 V4.0 已在服务器与微信开发工具中运行；本整理版需重新测试。正式微信发布尚未验证。

## 功能 Features

- 馆藏搜索、分类、推荐、图书详情与封面
- 读者注册、登录、借阅、预约、续借、归还申请
- 网页管理员审批、库存事务、多管理员管理与操作日志
- Excel 导入导出、运营数据统计、数据库备份
- 原生微信小程序读者端，通过 JSON API 与网页共享数据库

## 项目结构

```text
library_web/   Flask 后端、网页模板、集成测试
miniprogram/   微信小程序
docs/          部署、安全与使用说明
.github/       CI 工作流
```

## 本地运行 Quick start

需要 Python 3.11+（原部署使用 3.13）。

```bash
cd library_web
python -m venv .venv
```

Windows PowerShell: `.\.venv\Scripts\Activate.ps1`；macOS/Linux: `source .venv/bin/activate`。

```bash
python -m pip install -r requirements.txt
python test_v4.py
python -m flask --app app set-admin
python app.py
```

访问 http://127.0.0.1:5000 。管理员用户名为 `admin`，密码在终端交互设置，不提供默认密码。首次运行自动创建空数据库；通过管理后台添加图书或下载 Excel 模板导入自己的数据。测试脚本使用隔离的临时数据库。

## 微信小程序

1. 使用微信开发者工具导入 `miniprogram/`，选择自己的 AppID 或支持的测试号。
2. 修改 `miniprogram/utils/config.js`，将示例地址替换为自己的 HTTPS 后端。
3. 开发阶段可以使用工具的域名调试选项；正式发布必须配置符合微信要求的合法域名等条件。
4. 小程序使用读者账号登录；管理员通过网页后台审批。

## 部署与安全

见 [部署指南](docs/DEPLOY.md) 和 [安全说明](SECURITY.md)。
本仓库不包含生产数据库、真实读者数据、会话密钥、生产服务器地址或私人 AppID。
请勿将实际数据库和密钥提交到 GitHub。

## English overview

Smart Library is a learning-oriented library management system with a Flask web application,
SQLite persistence and a native WeChat Mini Program reader client. It supports catalog search,
borrowing requests, administrator approvals, stock management, Excel import/export and audit logs.
To run locally, install requirements, set an administrator password, and run `python app.py`.
Configure your own HTTPS endpoint for the mini program. No production data is distributed.

## License

尚未确定开源许可证。在仓库所有者确认授权并添加 LICENSE 前，不授予额外的复制、修改或分发许可。
