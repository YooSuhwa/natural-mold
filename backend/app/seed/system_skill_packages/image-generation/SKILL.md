---
name: image-generation
description: Use for imagegen requests to create, edit or make variations of an image, illustration, thumbnail, logo, icon, scene, product mockup, or visual concept from text.
version: 0.4.2
---

# Image Generation

Generate a new image from the user's text request through the configured image endpoint.

## Workflow

1. Turn the user's request into a concise image prompt. Preserve the user's language; if the user asks in Korean, pass a Korean prompt to the script. Read `references/image-studio-prompt.md` if the request is vague or needs stronger composition guidance.
   - For travel-guide requests such as "주말 여행 가이드 이미지 만들어줘", "후쿠오카 여행 가이드맵 만들어줘", or "울산 여행 가이드 이미지 만들어줘", use this Korean prompt shape before running the script:
     `[지역] 관광 가이드맵을 미니멀한 라인 아트 캐릭터를 사용한 모던한 에디토리얼 일러스트레이션으로 만들어 줘. 대표 랜드마크, 로컬 음식, 이동 동선, 주말 여행 분위기를 깔끔한 지도형 구성으로 표현해 줘. 영어 문구를 넣지 말고, 제목과 짧은 한글 라벨만 사용해 줘.`
2. Pick an aspect ratio from the user's intent:
   - `1:1` for icons, profile images, logos, and general square images.
   - `16:9` for thumbnails, banners, slides, and wide scenes.
   - `3:4` for posters, portraits, and vertical social images.
   - `9:16` for mobile wallpapers and stories.
3. Submit this command through the skill tool. The script prepares an offline request. Only Moldy can send it after the user approves the destination and cost.

```bash
python scripts/generate_image.py --prompt "IMAGE_PROMPT" --aspect-ratio "1:1" --image-size "1K"
```

Use `--aspect-ratio` with one of `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `4:1`, `1:4`.
Use `--image-size` with one of `512`, `1K`, `2K`, `4K`.
Do not pass `--model` unless the user explicitly asks for a model. By default the script uses the image model configured on the bound endpoint. Never request, read or print any credential values. If no model was configured, the fallback depends on the endpoint.
- OpenRouter (`openrouter.ai`): `openai/gpt-5.4-image-2` via `/chat/completions` with `modalities`.
- Other OpenAI-compatible endpoints: `gpt-image-2` via `/images/generations`.

For documents, identify the image placement and crop before describing the subject. Preserve the user's constraints on text, logos and negative space. Keep numerical labels, comparison charts and timelines editable in the document. Never draw figures or source citations into the photograph.

## Reference edits and document illustrations

For a new image, request approval before transmission. For edits and visual variants, describe the complete desired result, explicitly preserve what must stay unchanged, and pass the source with `--reference "filename.png"`. Repeat the flag for multiple references. Only use the exact names of PNG, JPEG or WebP files available in this conversation. Do not guess missing files, read other conversations, send URLs or paste image data into chat. Ask for the missing source if necessary. The bound image endpoint must support image edits. Never silently replace an edit with a text-only generation.

For a report or presentation, plan a consistent palette, subject, framing and negative space across the cover and section illustrations. Use separate prompts for distinct scenes. Use an attached diagram-design skill for diagrams with exact labels and connectors. Pass the saved filenames to the document skill. Show every generated result, including variants.

## Result

Presets and aspect ratios are requests. Use pixel_width and pixel_height from the saved PNG for document placement. If aspect_ratio_matched is false, report the actual shape and preserve proportions when fitting the image. Do not generate another paid image automatically.

The script writes the generated image into `OUTPUTS_DIR` and prints JSON including `output_path`.
After execution, show the generated image with:

```markdown
![image](/api/conversations/<thread_id>/files/<filename>)
```

Report a concise error without credentials. Do not retry unless the error explicitly indicates a transient failure. Refusals and policy errors are final. Mention image model settings only for configuration errors.
