# 本地清单与中断恢复

生成前建立任务目录，保存确认标题。helper 使用 Python 标准库，清单/hash/打包流式读取文件，不加载全部图片。图片标准化逐张使用 Pillow，macOS 没有 Pillow 时用 sips。

```bash
python3 scripts/delivery_manifest.py init --manifest '输出目录/交付清单.json' --titles '输出目录/确认标题.json'
```

标题输入支持字符串数组，或 `{ "selected": [{"title":"标题"}] }`。新清单每个标题默认登记 9:16、3:4、4:3、16:9 四项，指定 `--ratios` 可只登记用户要求的比例。`init` 拒绝覆盖已有清单。

切换到 2026-12-15.1 时，以标题是否已有出图记录划分。已有出图的标题继续按原清单做原定比例，历史成品无须补 3:4。旧批次里尚未出图的标题另建四比例清单，并从旧清单的待做分派中排除这些标题。为避免同一批两份清单重复生产，先保存新旧标题名单再派发。已验收的旧清单继续按原比例校验和打包。

先看原图，再标准化；随后看最终文件，逐字比对标题和标点、确认人物身份、无额外文字、构图不裁切，才能登记。accept 已验收且 hash 未变化的条目会拒绝重复登记；文件变化后须重新看图再登记：

```bash
python3 scripts/prepare_delivery.py '生成原图.png' --title '原标题' --ratio 9:16 --output-dir '输出目录'
python3 scripts/delivery_manifest.py accept --manifest '输出目录/交付清单.json' --title '原标题' --ratio 9:16 --file '输出目录/原标题 9-16.png' --visual-pass --review '输出目录/原标题 9-16.review.json'
python3 scripts/delivery_manifest.py check --manifest '输出目录/交付清单.json'
```

`--visual-pass` 是执行者实际看图验收的声明，脚本本身不识别文字/脸。不得为通过脚本而虚假勾选。accept 技术验证后记录相对文件名、大小、SHA256、验收时间。提示词、原图路径及失败原因可由 agent 另存生产日志，不保存飞书凭据。

check 会列出 pending/缺失/名称尺寸错误/hash变化；全部通过时输出唯一 upload allowlist。图片被替换后旧验收失效，必须重新看最终文件再 accept，不仅更新 hash。源图横竖方向不符或偏离目标比例超过 10% 时标准化拒绝，回到源图映射/生成阶段检查，不能强裁标题。

```bash
python3 scripts/delivery_manifest.py zip --manifest '输出目录/交付清单.json' --output '输出目录/视频封面.zip'
```

ZIP 只包含全量通过清单的独立 PNG，保留中文 UTF-8 文件名，不合并画布，不加清单/素材。已有 ZIP 拒绝覆盖，换新名字；PNG 无损，不用 JPEG 再压缩。

恢复步骤：读确认标题和清单 → check → 看缺失/失败项 → 逐张补齐；已验收且未变化的图不重做。并发只用于远端生图；工作线程不写清单，主流程逐项串行验收和登记。每个 title×ratio 使用唯一任务 ID 和独立临时目录。遇 429/usage_limit_reached 立即停派并记录断点；偶发超时只允许间隔后重试该图一次。上传恢复读飞书回执并核对远端，不能仅凭本地清单推断上传成功。用户若只要求上传，不重新生图。阶段间及时保存，可拆为“提取”“制作”“上传”三个独立请求。

## 新版结构化验收（2026-11-16.1）

新建清单带 review_required=true，accept 必须传 --review。记录结构：

```json
{
  "title": "完整原标题",
  "ratio": "9:16",
  "sha256": "实际最终PNG的SHA256",
  "highlight_text": "原标题中的精确子串或空字符串",
  "observations": {
    "copy": "逐字、标点、文件名对应的实际核对结果",
    "typography": "对照哪张锚点；字形、笔画、字距是否自然",
    "emphasis": "强调哪些字、为什么它们是信息重点",
    "layout": "实际断行、边距、人物与标题比例、空白分配",
    "identity": "脸、眼镜、发型、服装与人物源图的对照结果",
    "props": "实际道具及与主题的关系、是否出现多余文字",
    "color_texture": "配色、纸卡层次、纹理强度和文字对比",
    "thumbnail": "约320像素宽查看时的实际阅读结果",
    "generation": "实际生成工具及原图/完整提示词记录的位置，一体生成情况"
  }
}
```

示例中的说明必须替换为真实观察，不得原样作为合格记录。脚本拒绝缺项、错标题/比例/哈希、非标题子串的标红、同标题已验收比例间标红不一致。记录只证明声明完整，不证明声明真实，仍须实际看图。

旧清单保持可读且不自动重做旧图；check 返回 review_required=false 表明它使用旧验收机制。若用户要求按新版重新验收，应逐张检查后另建新版任务清单，不仅修改版本标志或复制旧的“通过”。
