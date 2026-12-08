# 发布到 GitHub 的清单

本地仓库已按公开项目整理好；下面这些需要在 GitHub 网页端或你本机完成。

## 1. 建仓库 / 设置远端

- 仓库名：`codex-spring`，建议 Public。
- Description：`让 ChatGPT 桌面端内置的 Codex 用上任意 OpenAI 兼容模型的轻量协议桥`
- Topics（最多 20 个，挑 5–8 个即可）：`codex`、`chatgpt-desktop`、`openai-compatible`、`responses-api`、`proxy`、`python`、`litellm-alternative`、`macos`
- 如果本地还没 remote：

```bash
git remote add origin https://github.com/HanShan006/codex-spring.git
git branch -M main
```

## 2. 提交与推送

```bash
python3 -m unittest discover -s tests -v
git add -A
git commit -m "feat: add codex-spring protocol bridge with auto-continue"
git push -u origin main
```

确认 CI 出现在 Actions 页面且全绿；README 里的 CI 徽章会随之生效。

## 3. GitHub 设置

- Settings → General → Features：勾选 Issues；Discussions 可选。
- Settings → Actions → General：Workflow permissions 保持只读。
- 建议开启 Dependabot（虽然零依赖，CI action 版本的更新仍有价值）。
- 如有 Sponsor 需求再添加 `.github/FUNDING.yml`，没有就别放空文件。

## 4. 发第一个 Release

```bash
git tag -a v0.3.0 -m "v0.3.0"
git push origin v0.3.0
```

然后在 GitHub 上以 `v0.3.0` 创建 Release，直接贴 `CHANGELOG.md` 的 0.3.0 段落。
**先确认 tag 指向包含全部文件的那个 commit**，不要把只有 `.gitattributes` 的 Initial commit 打上版本。

## 5. 发布后自检

- [ ] README 里的 clone 地址、CI 徽章指向正确仓库
- [ ] Issues 模板可选到 Bug / Feature 两项
- [ ] 从零 clone 一遍，`python3 spring_proxy.py --version` 输出 `0.3.0`
- [ ] `python3 -m unittest discover -s tests` 全绿
- [ ] 没有把 API key、调试 dump、个人路径提交进去
