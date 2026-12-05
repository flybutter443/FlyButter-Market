# FlyButter Open-Source Plugin Market

[![Sync Market](https://github.com/flybutter443/FlyButter-Market/actions/workflows/sync-market.yml/badge.svg)](https://github.com/flybutter443/FlyButter-Market/actions/workflows/sync-market.yml)

**FlyButter 官方开源插件市场** —— 零服务器成本，由 GitHub Actions 自动发现、从源码构建、使用 Ed25519 签名并通过 GitHub Pages 发布标准 `index.json` 索引。

- 市场索引地址：`https://flybutter443.github.io/FlyButter-Market/index.json`
- 网页目录：`https://flybutter443.github.io/FlyButter-Market/`
- 签名公钥：[`trust/flybutter-oss.pub`](./trust/flybutter-oss.pub)（开源版 [FlyButter](https://github.com/flybutter443/FlyButter) 默认已内置，开箱即用）

---

## 插件发现与收录机制

### 1. 官方开源插件（`flybutter443/*`）

给 `flybutter443` 下的公开插件仓库添加 GitHub Topic 标签 **`flybutter-plugin`**，并发布符合语义化版本的 GitHub Release（如 `v1.0.0` 或 `v1.0.0-pre.1`）。

GitHub Actions 每小时（或手动触发 `Sync FlyButter Open-Source Plugin Market`）会自动完成：

1. 扫描带有 `flybutter-plugin` 标签的仓库及其最新稳定版 / 测试版 Release；
2. 下载源码并执行仓库内的 `scripts/build-packages.sh`（插件包仓库）或 `build.sh`（单插件仓库）；
3. 使用开源市场专用 Ed25519 私钥执行 `flybutter-center plugin-publish` 校验、签名并打包 `.tar.gz`；
4. 将签名包上传到本仓库的 `bundles` Release，并更新 `catalog/index.json` 发布到 GitHub Pages。

### 2. 社区第三方开源插件

为保障用户安全（FlyButter 默认开启 `PLUGIN_SIGNATURE_MODE=required`），不会自动构建陌生仓库代码。社区插件作者只需：

1. 按照 [FlyButter 插件开发规范](https://github.com/flybutter443/FlyButter/blob/main/contracts/plugin-authoring.md) 完成插件并给自己的仓库加上 Topic 标签 **`flybutter-plugin`**；
2. 发布 `vX.Y.Z` GitHub Release；
3. 向本仓库提交 PR，把 `"your-name/your-plugin-repo"` 加入 [`registry.json`](./registry.json) 的 `extraRepos` 数组。审核合并后即可自动构建签名并上架到开源插件市场。

---

## 仓库目录要求

你的插件仓库满足以下任一结构即可被自动构建：

- **多插件包结构（推荐，在插件中心显示为完整卡片）**：
  - 根目录包含 `flybutter-package.json`（`id`、`name`、`description`、`icon`）
  - 根目录包含 `scripts/build-packages.sh`，运行后产出 `packages/<plugin-id>/manifest.json`、`packages/<plugin-id>/bin/worker` 等文件
- **单插件结构**：
  - 根目录包含 `manifest.json` 与 `build.sh`（接受输出目录作为 `$1`，参考 [`examples/hello-plugin`](https://github.com/flybutter443/FlyButter/tree/main/examples/hello-plugin)）

---

## 本地校验

```bash
python3 scripts/test_sync_market.py
```

## License

Market scripts, registry metadata, and generated site templates in this repository are licensed under the [Apache License 2.0](./LICENSE). Individual plugins retain their own licenses as declared in their respective repositories.
