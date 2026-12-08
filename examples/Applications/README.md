# macOS 登录项启动器（launchd 被拒时的退路）

某些 macOS 版本会在加载 launchd plist 时返回 `Load failed: 5: Input/output error`。
这时用一个最朴素的 `.app` 包放进「系统设置 → 通用 → 登录项」即可。

## 制作

```bash
mkdir -p "$HOME/Applications/CodexSpring.app/Contents/MacOS"
cp launcher.sh "$HOME/Applications/CodexSpring.app/Contents/MacOS/CodexSpring"
chmod +x "$HOME/Applications/CodexSpring.app/Contents/MacOS/CodexSpring"
cat > "$HOME/Applications/CodexSpring.app/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>CodexSpring</string>
  <key>CFBundleIdentifier</key><string>local.codex-spring</string>
  <key>CFBundleExecutable</key><string>CodexSpring</string>
  <key>CFBundlePackageType</key><string>APPL</string>
</dict></plist>
EOF
open "$HOME/Applications/CodexSpring.app"
```

然后把 `CodexSpring.app` 加进登录项。

## 注意

- `launcher.sh` 里的 `SPRING_DIR` / `UPSTREAM` / `MODEL` 改成你的实际值；
- API key 不放这里，仍然只放 `~/.codex/config.toml`；
- 日志默认写到 `~/.codex/codex-spring/proxy.err.log`，注意其中可能含调试内容。
