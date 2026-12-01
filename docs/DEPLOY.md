# 部署指南

- 新部署：使用 Python 虚拟环境安装 library_web/requirements.txt。
- 将 WSGI 入口配置为 `from app import app as application`，并确保 library_web 在 Python 模块搜索路径中。
- 使用 HTTPS，保持会话 Cookie 安全设置；`python app.py` 仅供本机开发。
- 执行 `python -m flask --app app set-admin` 设置管理员。
- 执行 `python -m flask --app app check-db` 检查数据库。
- 执行 `python -m flask --app app backup-db` 备份数据库。若自定义 LIBRARY_DB，备份仍写至项目父目录。
- 升级已有系统时先暂停写入，备份数据库与源文件，使用副本验证迁移后再更新生产代码。
- 本开源准备版没有绑定原生产服务器。小程序需设置自己的 HTTPS 地址。
- 正式微信发布需自行完成主体、类目、域名及其他平台要求。
