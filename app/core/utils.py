import os

from app.core.frame_utils import infer_frame_dimensions, normalize_pixel_format, nv12_to_bgr


def save_frame(frame_data, save_path: str):
    import cv2
    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    frame_data = frame_data.copy()

    pixel_format = 'rgb24'
    if getattr(frame_data, 'ndim', 0) == 2:
        try:
            infer_frame_dimensions(frame_data, pixel_format='nv12')
            pixel_format = 'nv12'
        except Exception:
            pixel_format = 'gray'

    pixel_format = normalize_pixel_format(pixel_format)
    if pixel_format == 'nv12':
        image = nv12_to_bgr(frame_data)
    elif pixel_format == 'gray':
        image = frame_data
    else:
        image = cv2.cvtColor(frame_data, cv2.COLOR_RGB2BGR)

    cv2.imwrite(save_path, image)


def calculate_iou(box1, box2):
    """计算两个边界框的IoU (Intersection over Union)."""
    x1 = max(box1[0], box2[0])
    y1 = max(box1[1], box2[1])
    x2 = min(box1[2], box2[2])
    y2 = min(box1[3], box2[3])
    intersection_area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    if intersection_area <= 0.0:
        return 0.0
    box1_area = max(0.0, box1[2] - box1[0]) * max(0.0, box1[3] - box1[1])
    box2_area = max(0.0, box2[2] - box2[0]) * max(0.0, box2[3] - box2[1])
    union_area = box1_area + box2_area - intersection_area
    return intersection_area / union_area if union_area > 0.0 else 0.0
