"""Vision Watcher - 屏幕截图和视觉摘要生成器

定期截取屏幕内容，调用 vision model 生成摘要，写入 .personai/vision-context.json
供主进程读取并注入对话上下文。
"""

__version__ = "0.1.0"
