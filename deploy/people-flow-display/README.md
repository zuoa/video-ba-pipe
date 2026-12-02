# HDMI TX1 客流大屏部署

大屏显示指定客流区域的今日进出次数和最近 6 张人物裁剪图。抓拍供值班人员查看。Linux 桌面主机通过 HDMI TX1 输出，客流服务可以部署在同一主机或另一台机器上。

大屏默认关闭。完成部署后，管理员在「系统设置 → HDMI 客流大屏」中开启并点击「保存配置」。接入 HDMI 的显示主机会自动启动大屏。关闭并保存后，显示主机退出大屏，客流计数继续运行。

## 客流服务

1. 在管理后台「客流统计」的区域设置中创建一个大屏专用区域并关联计数编排。保存并选中区域，从地址栏的 `region` 参数复制 32 位区域 ID。
2. 在可信终端生成设备令牌和 SHA-256 摘要。原始令牌仅写入显示主机的 Nginx 配置，服务端只需摘要。配置文件通过受控路径传送。

   ```sh
   display_token=$(openssl rand -hex 32)
   printf '%s' "$display_token" | openssl dgst -sha256 -r | cut -d' ' -f1
   ```

3. 在部署目录的 `.env` 设置变量，更新到含大屏接口的 API 镜像。使用当前部署的 Compose 生成参数更新 Compose，再重建 API 服务。CPU、Jetson 和 RKNN 模板的 API 服务名为 `api`，CUDA 模板为 `app`。

   ```dotenv
   PEOPLE_FLOW_DISPLAY_REGION_ID=<区域 ID>
   PEOPLE_FLOW_DISPLAY_TOKEN_SHA256=<小写 SHA-256 摘要>
   ```

   抓拍链接使用 API 的 `JWT_SECRET` 签名，有效期 30 秒，取图时仍需设备令牌。生产部署使用现有的随机 `JWT_SECRET`，并随 API 更新显示主机上的 `index.html` 和 `display.js`。

   修改区域包含的编排会改变大屏的统计范围。删除该区域会让大屏提示检查配置。轮换令牌时生成新令牌及摘要，更新部署目录的 `.env` 和显示主机的 Nginx 配置。先运行 `docker compose up -d --no-deps --force-recreate api` 重建 API 容器（CUDA 使用 `app`），再重载 Nginx。重建容器会读取新摘要。

## 显示主机

1. 在 Linux 主机安装 Nginx、Python 3 和 Chromium。将 `index.html`、`display.css`、`display.js` 和 `kiosk.py` 安装到 `/opt/video-ba-pipe/people-flow-display/`。
2. 将 `nginx.conf.example` 放入系统 Nginx 的 HTTP 配置目录（如 `/etc/nginx/conf.d/people-flow-display.conf`）。配置中替换两处上游域名，以及 `REPLACE_WITH_DEVICE_TOKEN`。远程部署使用 HTTPS，上游证书的 CA 必须包含在 `proxy_ssl_trusted_certificate` 指向的 CA 文件中。后端同机时也可以将 `proxy_pass` 设为 `http://127.0.0.1:5002`，并将代理 Host 设为 `127.0.0.1:5002`。限制该配置文件仅管理员可读，运行 `nginx -t` 后重载。访问 `http://127.0.0.1:8771/` 确认页面可访问，开启大屏后再核对数据及抓拍。
3. 在设备上拔插 HDMI TX1，查看哪个 DRM 连接器状态从 `disconnected` 变为 `connected`。记录该目录名。以下命令适用于 HDMI 驱动通过 DRM 暴露接口状态的 Linux 主机。

   ```sh
   for status in /sys/class/drm/card*-HDMI-*/status; do
       [ -r "$status" ] || continue
       printf '%s %s\n' "$status" "$(cat "$status")"
   done
   ```

4. 创建专用非管理员桌面用户，配置显示管理器自动登录该用户。接屏登录后，在桌面显示设置里仅启用 TX1，选择屏幕支持的 1080p @ 60 Hz，并关闭自动锁屏和熄屏。
5. 将 `people-flow-kiosk.desktop` 装到该用户的 `~/.config/autostart/`，把 `Exec` 里的连接器名称和 Chromium 路径改为实机值。重新登录后，脚本每 2 秒读取一次端口状态。HDMI 接入时查询后台开关，确认已开启后才启动全屏浏览器。拔线或后台关闭时退出。重新接线、重新开启或浏览器意外退出时会恢复大屏。

   若使用 Ubuntu 的 Chromium Snap，在 `Exec` 末尾加上 `--profile-dir /home/kiosk/snap/chromium/common/people-flow-kiosk`，将 `/home/kiosk` 换成桌面用户的实际主目录。该目录位于 Chromium Snap 的用户数据区，可跨 Snap 更新使用。 [Snap 用户数据目录](https://snapcraft.io/docs/reference/administration/data-locations/)

已有显示主机升级时，同步更新 `kiosk.py`、页面文件和 Nginx 配置。重载 Nginx 后重新登录专用桌面用户，使启动脚本读取管理后台的开关。

## 实机验收

- 验证带线冷启动，以及无线上电后插线。确认全屏出现在 TX1，1920×1080 下可看到完整的两行抓拍。
- 保持 HDMI 接入。验证大屏在默认关闭时保持退出，开启并保存后自动启动，关闭并保存后自动退出。
- 对照管理后台使用同一区域核对计数和抓拍方向。断开上游网络时应保留最后一次成功数据并显示时间，恢复后应继续更新。
- 拔掉显示线后查看 Chromium 专用配置目录对应的进程及请求是否停止。重插后应再次全屏，客流分析和累计计数持续运行。
