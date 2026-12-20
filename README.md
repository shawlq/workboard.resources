# Resources

本机资源面板：CPU / GPU / 散热 / 统一内存 / 显存 / 进程，以及 Windows 主机在线与锁屏状态。每 5 秒刷新。

Board 首页不再内嵌这块面板；在 Applications 中点击 **Resources** 打开本服务。

## 端口

默认 **12007**（见 `config.json`）。

## 启停

```bash
cd ~/workdir/workboard/apps/resources
chmod +x run.sh service.sh
./service.sh start
./service.sh status
./service.sh stop
```

前台调试：`./run.sh`

浏览器访问：`http://<本机IP>:12007/`

## 配置 `config.json`

| 字段 | 说明 |
|------|------|
| `host` / `port` | 监听地址，默认 `0.0.0.0:12007` |
| `windows.host` / `windows.user` / `windows.identity_file` | Windows 监控目标，默认 `192.168.1.2`、`atom`、`~/.ssh/id_ed25519` |

`GET /api/resources` 返回当前快照。Windows 先 Ping，在线后再 SSH 检查 `LogonUI`：离线 / 使用中 / 锁屏；Ping 通但 SSH 失败时显示在线且状态未知。
