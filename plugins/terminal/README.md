# 远程终端（terminal）

AUPS 插件：浏览器里的多标签终端，支持 SSH 远程主机与本机 shell。

## 能力

- **多标签**：`＋ 新建` 开新标签，标题跟随远端 shell 动态变化，`Ctrl+Shift+T/W` 新建/关闭
- **SSH 远程主机**：密钥或密码认证，主机清单集中管理，一键测试连通性
- **本机 shell**：面板所在主机的登录 shell（默认开启，可在设置里关闭）
- **保留会话**：页面关闭/断网后 shell 继续存活，重连自动回放画面（512KB 输出历史），
  并触发 SIGWINCH 让 htop/vim 等 TUI 全量重绘；超过回收时长无人重连则清理
- **主题与字号**：7 套配色、字号缩放，选择记在浏览器本地
- **复制/粘贴**：桌面快捷键与移动端长按兜底（移动 WebView 的 xterm 选择常失灵）

## 安全

| 层 | 机制 |
|---|---|
| 入口 | 复用面板登录态（会话 token）；WebSocket 用 query token 校验，非浏览器页面拿不到 |
| 隔离 | 会话按面板用户名隔离：一个用户 list/kill/attach 不到别人的会话 |
| 访问范围 | 默认仅管理员（可在设置改成所有登录用户） |
| 密码 | 主机密码以本机主密钥做校验加密后落盘（0600），不存明文；解密失败明确报错 |
| 私钥 | 只记录路径不复制内容，且限制在插件 keys 目录或 `~/.ssh` 内 |
| 注入 | 全程 argv 数组直接 exec，不经 shell；主机/用户/端口做字符白名单校验 |
| 主机指纹 | 首次连接 `accept-new` 记录到插件自己的 known_hosts，之后校验 |

## 依赖

- 系统：`openssh-client`（必需）、`sshpass`（仅密码认证需要）
- Python：仅标准库 + 面板已有的 FastAPI
- 前端：xterm.js 与 fit 插件随插件安装（`module/assets/`），不依赖 CDN

## 使用

1. 插件中心启用「远程终端」→ 卡片入口进入
2. 主机页添加 SSH 主机（密钥认证填私钥路径，密码认证填密码）→ 点「测试」确认连通
3. 终端页选择目标 → `＋ 新建`

CLI：

```bash
aups plugins terminal list                      # 主机清单
aups plugins terminal add web1 10.0.0.5 --key /root/.ssh/id_ed25519 --user root
aups plugins terminal test <id>                 # 连通性测试
aups plugins terminal sessions                  # 活动会话
aups plugins terminal settings                  # 插件设置
```

## 已知限制

- 服务进程重启会丢失全部会话（PTY 固有限制）
- 仅 Linux（依赖 pty/termios）
- 本机 shell 以面板进程身份运行（面板通常为 root），请勿把面板暴露到公网
