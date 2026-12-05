# GoVacation

面向个人/独立多用户的轻量级 B/S 假期记录与规划系统（Python + FastAPI + Jinja2 + SQLite），专为移动端浏览器与低配云服务器（2C2G / 3M 带宽 / Ubuntu 24.04）优化。

## 核心特性

- **多独立用户 + 管理员后台**：
  - 固定管理员账号 `admin`（初始密码 `demon5254`，数据库使用 PBKDF2-SHA256 加盐加密存储），登录后进入独立管理后台；
  - 后台提供服务器实时运行状态（CPU、内存、磁盘、数据库体积、运行时长）与手动注册/启停/重置普通用户功能，不开放公开注册；
  - 普通用户首次登录提供一键导入精简基础模板（仅含 `年假`、`病假`、`事假`）。
- **三种假期模式覆盖完整规则**：
  - **固定周期假**（如年假、探亲假）：支持自定义最小粒度（`0.5` / `1` 天）、可分次数上限（最后一次未休完弹窗提醒）、跨年延期截止日与延期天数缩减上限；
  - **灵活补休池**：支持随时 `+ 加补休`（按 `获得日` 登记）、按批独立滚动过期（FIFO 最先到期优先跨批扣减）以及无时限累计上限持续提醒；
  - **无限制假**（病假、事假等）：无需预先配置天数和次数，随请随记，亦可随时修改为固定额度。
- **内嵌交互日历选择器**：
  - 支持跨月区间连选与单击微调剔除中间任意日期（仅占 1 次拆分，日历精准高亮实际休假日）；
  - 粒度为 `0.5` 天时，日历格子自动拆分为上午/下午两块，点击即选。
- **零外部依赖、免 Nginx 直连**：
  - 静态资源全部本地化，内置 GZip 压缩与强缓存，适配 3M 公网带宽与 `IP:端口` 直连部署。

## 本地开发（Windows）

需要 Python 3.10+（推荐 3.12）：

```powershell
cd D:\Project\GoVacation
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

运行单元测试：

```powershell
.\.venv\Scripts\pytest -v
```

## Ubuntu 24.04 云服务器部署

上传项目目录到服务器（如 `/opt/GoVacation`）后执行：

```bash
cd /opt/GoVacation
sudo bash scripts/deploy_ubuntu.sh 18080
```

在云厂商安全组放行对应端口（例如 `18080`），手机浏览器访问 `http://<公网IP>:18080` 即可使用。

### 忘记管理员密码应急重置

SSH 登录服务器后在项目目录执行以下命令，即可将 `admin` 重置回默认初始密码（无需重启服务，登录后可在后台右上角「修改密码」重新设置）：

```bash
cd /opt/GoVacation
.venv/bin/python scripts/reset_admin_password.py
```
