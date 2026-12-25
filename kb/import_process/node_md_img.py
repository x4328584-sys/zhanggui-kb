"""图片节点兼容导入入口，与现有 process_images 使用同一实现。"""

from image_processing import process_images as node_md_img

__all__ = ["node_md_img"]
