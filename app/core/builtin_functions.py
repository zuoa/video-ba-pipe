import math
from dataclasses import dataclass
from itertools import product
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.core.algorithm import BaseAlgorithm


SINGLE_INPUT_FUNCTIONS = frozenset({
    'height_ratio_frame', 'width_ratio_frame', 'area_ratio_frame', 'size_absolute',
})
DUAL_INPUT_RATIO_FUNCTIONS = frozenset({'area_ratio', 'height_ratio', 'width_ratio'})


@dataclass
class FunctionMeasurements:
    count: int = 0
    minimum: Optional[float] = None
    maximum: Optional[float] = None

    def record(self, value: float) -> None:
        value = float(value)
        if not math.isfinite(value):
            return
        self.count += 1
        self.minimum = value if self.minimum is None else min(self.minimum, value)
        self.maximum = value if self.maximum is None else max(self.maximum, value)

    def record_array(self, values: np.ndarray) -> None:
        finite = values[np.isfinite(values)]
        if finite.size == 0:
            return
        self.count += int(finite.size)
        arr_min = float(finite.min())
        arr_max = float(finite.max())
        self.minimum = arr_min if self.minimum is None else min(self.minimum, arr_min)
        self.maximum = arr_max if self.maximum is None else max(self.maximum, arr_max)


def get_box_area(box: Tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = box
    return (x2 - x1) * (y2 - y1)


def get_box_height(box: Tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = box
    return y2 - y1


def get_box_width(box: Tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = box
    return x2 - x1


def get_box_center(box: Tuple[float, float, float, float]) -> Tuple[float, float]:
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2, (y1 + y2) / 2)


def _intersection_area(box1, box2):
    x1_1, y1_1, x2_1, y2_1 = box1
    x1_2, y1_2, x2_2, y2_2 = box2
    width = min(x2_1, x2_2) - max(x1_1, x1_2)
    height = min(y2_1, y2_2) - max(y1_1, y1_2)
    return width * height if width > 0 and height > 0 else 0.0


def calculate_iou(box1: Tuple[float, float, float, float],
                  box2: Tuple[float, float, float, float]) -> float:
    inter_area = _intersection_area(box1, box2)
    if inter_area == 0:
        return 0.0
    area1 = get_box_area(box1)
    area2 = get_box_area(box2)
    union_area = area1 + area2 - inter_area
    
    return inter_area / union_area if union_area > 0 else 0.0


def calculate_distance(box1: Tuple[float, float, float, float], 
                       box2: Tuple[float, float, float, float]) -> float:
    c1 = get_box_center(box1)
    c2 = get_box_center(box2)
    return ((c1[0] - c2[0])**2 + (c1[1] - c2[1])**2)**0.5


def _box_in_frame_pixels(detection, config):
    box = detection['box']
    width = config.get('frame_width')
    height = config.get('frame_height')
    if width and height:
        return BaseAlgorithm.box_to_frame_pixels(box, width, height)
    return box


def _measured_boxes(detections, config, measure):
    for detection in detections:
        box = _box_in_frame_pixels(detection, config)
        yield detection, box, measure(box)


def _unique_coverage_pairs(input_a, input_b, pairing):
    if not isinstance(pairing, dict):
        raise ValueError("覆盖率配对配置必须为对象")
    reference_input = pairing.get('reference_input', 'input_b')
    if reference_input not in ('input_a', 'input_b'):
        raise ValueError("参考框必须选择输入 A 或输入 B")
    min_coverage = pairing.get('min_coverage', 0.8)
    if type(min_coverage) not in (int, float) or not 0 < min_coverage <= 1:
        raise ValueError("最低覆盖率必须大于 0 且不超过 1")

    reference_is_a = reference_input == 'input_a'
    references, targets = (input_a, input_b) if reference_is_a else (input_b, input_a)
    for target in targets:
        target_box = target[1]
        target_area = get_box_area(target_box)
        if not math.isfinite(target_area) or target_area <= 0:
            continue
        matched_reference = None
        for reference in references:
            coverage = _intersection_area(target_box, reference[1]) / target_area
            if coverage < min_coverage and not math.isclose(coverage, min_coverage, rel_tol=1e-12):
                continue
            if matched_reference is not None:
                break  # A second qualifying reference makes the target ambiguous.
            matched_reference = reference, coverage
        else:
            if matched_reference is not None:
                reference, coverage = matched_reference
                pair = (reference, target) if reference_is_a else (target, reference)
                yield (*pair, coverage)


def _compare_input_ratios(
    detections_a, detections_b, config, measure, function_name,
    default_threshold, default_operator, measurements, *, coverage_pairing=None,
):
    denominator_input = config.get('denominator_input', 'input_b')
    if denominator_input not in ('input_a', 'input_b'):
        raise ValueError("分母必须选择输入 A 或输入 B")
    if not detections_a or not detections_b:
        return []

    threshold = config.get('threshold', default_threshold)
    operator = config.get('operator', default_operator)
    input_a = tuple(_measured_boxes(detections_a, config, measure))
    input_b = tuple(_measured_boxes(detections_b, config, measure))
    pairs = (
        _unique_coverage_pairs(input_a, input_b, coverage_pairing)
        if coverage_pairing is not None
        else ((a, b, None) for a, b in product(input_a, input_b))
    )
    results = []
    for (det_a, _, size_a), (det_b, _, size_b), coverage in pairs:
        numerator, denominator = (size_b, size_a) if denominator_input == 'input_a' else (size_a, size_b)
        if denominator == 0:
            continue

        ratio = numerator / denominator
        if measurements is not None:
            measurements.record(ratio)
        matched = False
        if operator == 'less_than':
            matched = ratio < threshold
        elif operator == 'greater_than':
            matched = ratio > threshold
        elif operator == 'equal':
            matched = abs(ratio - threshold) < 0.01

        if matched:
            result = {
                'object_a': det_a,
                'object_b': det_b,
                'ratio': ratio,
                'threshold': threshold,
                'matched': True,
                'function': function_name,
            }
            if coverage is not None:
                result['coverage'] = coverage
            results.append(result)

    return results


class BuiltinFunction:

    @staticmethod
    def area_ratio(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        return _compare_input_ratios(
            detections_a, detections_b, config, get_box_area, 'area_ratio', 0.7, 'less_than', measurements,
        )

    @staticmethod
    def height_ratio(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        return _compare_input_ratios(
            detections_a, detections_b, config, get_box_height, 'height_ratio', 0.3, 'greater_than', measurements,
            coverage_pairing=config.get('coverage_pairing'),
        )

    @staticmethod
    def width_ratio(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        return _compare_input_ratios(
            detections_a, detections_b, config, get_box_width, 'width_ratio', 0.5, 'greater_than', measurements,
        )

    @staticmethod
    def iou_check(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        if not detections_a or not detections_b:
            return []
        threshold = config.get('threshold', 0.5)
        operator = config.get('operator', 'greater_than')

        ba = np.asarray([det['box'][:4] for det in detections_a], dtype=np.float64)
        bb = np.asarray([det['box'][:4] for det in detections_b], dtype=np.float64)
        inter_w = np.minimum(ba[:, None, 2], bb[None, :, 2]) - np.maximum(ba[:, None, 0], bb[None, :, 0])
        inter_h = np.minimum(ba[:, None, 3], bb[None, :, 3]) - np.maximum(ba[:, None, 1], bb[None, :, 1])
        inter = np.where((inter_w > 0.0) & (inter_h > 0.0), inter_w * inter_h, 0.0)
        area_a = (ba[:, 2] - ba[:, 0]) * (ba[:, 3] - ba[:, 1])
        area_b = (bb[:, 2] - bb[:, 0]) * (bb[:, 3] - bb[:, 1])
        union = area_a[:, None] + area_b[None, :] - inter
        iou_mat = np.zeros((len(detections_a), len(detections_b)), dtype=np.float64)
        np.divide(inter, union, out=iou_mat, where=(inter > 0.0) & (union > 0.0))

        if measurements is not None:
            measurements.record_array(iou_mat)

        if operator == 'less_than':
            matched = iou_mat < threshold
        elif operator == 'greater_than':
            matched = iou_mat > threshold
        elif operator == 'equal':
            matched = np.abs(iou_mat - threshold) < 0.01
        else:
            return []

        rows, cols = np.nonzero(matched)
        return [
            {
                'object_a': detections_a[i],
                'object_b': detections_b[j],
                'iou': float(iou_mat[i, j]),
                'threshold': threshold,
                'matched': True,
                'function': 'iou_check',
            }
            for i, j in zip(rows.tolist(), cols.tolist())
        ]

    @staticmethod
    def distance_check(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        if not detections_a or not detections_b:
            return []
        threshold = config.get('threshold', 100.0)
        operator = config.get('operator', 'less_than')

        ba = np.asarray([det['box'][:4] for det in detections_a], dtype=np.float64)
        bb = np.asarray([det['box'][:4] for det in detections_b], dtype=np.float64)
        cax = 0.5 * (ba[:, 0] + ba[:, 2])
        cay = 0.5 * (ba[:, 1] + ba[:, 3])
        cbx = 0.5 * (bb[:, 0] + bb[:, 2])
        cby = 0.5 * (bb[:, 1] + bb[:, 3])
        dist_mat = np.hypot(cax[:, None] - cbx[None, :], cay[:, None] - cby[None, :])

        if measurements is not None:
            measurements.record_array(dist_mat)

        if operator == 'less_than':
            matched = dist_mat < threshold
        elif operator == 'greater_than':
            matched = dist_mat > threshold
        elif operator == 'equal':
            matched = np.abs(dist_mat - threshold) < 1.0
        else:
            return []

        rows, cols = np.nonzero(matched)
        return [
            {
                'object_a': detections_a[i],
                'object_b': detections_b[j],
                'distance': float(dist_mat[i, j]),
                'threshold': threshold,
                'matched': True,
                'function': 'distance_check',
            }
            for i, j in zip(rows.tolist(), cols.tolist())
        ]


    @staticmethod
    def height_ratio_frame(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        """
        检测框在画面内的可见高度占图片高度的比例

        Args:
            detections_a: 检测结果列表
            detections_b: 未使用（保持接口一致性）
            config: 配置字典，需包含：
                - threshold: 阈值（0-1之间的比例）
                - operator: 运算符 ('less_than', 'greater_than', 'equal')
                - frame_height: 图片高度（像素）
                - frame_width: 图片宽度（像素，可选，用于排除画面左右之外的框）

        Returns:
            匹配的检测结果列表
        """
        threshold = config.get('threshold', 0.3)
        operator = config.get('operator', 'greater_than')
        frame_height = config.get('frame_height', 1080)
        frame_width = config.get('frame_width')
        if frame_height <= 0 or (frame_width is not None and frame_width <= 0):
            return []

        results = []
        for det_a in detections_a:
            x1, y1, x2, y2 = _box_in_frame_pixels(det_a, config)
            if x2 <= x1 or (frame_width is not None and (x2 <= 0 or x1 >= frame_width)):
                continue
            visible_height = min(y2, frame_height) - max(y1, 0)
            if visible_height <= 0:
                continue
            ratio = visible_height / frame_height
            if measurements is not None:
                measurements.record(ratio)

            matched = False
            if operator == 'less_than':
                matched = ratio < threshold
            elif operator == 'greater_than':
                matched = ratio > threshold
            elif operator == 'equal':
                matched = abs(ratio - threshold) < 0.01

            if matched:
                results.append({
                    'object_a': det_a,
                    'ratio': ratio,
                    'threshold': threshold,
                    'matched': True,
                    'function': 'height_ratio_frame',
                    'alert_message': f"检测框高度占图片 {ratio*100:.1f}%"
                })

        return results

    @staticmethod
    def width_ratio_frame(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        """
        检测框宽度占图片宽度的比例

        Args:
            detections_a: 检测结果列表
            detections_b: 未使用（保持接口一致性）
            config: 配置字典，需包含：
                - threshold: 阈值（0-1之间的比例）
                - operator: 运算符 ('less_than', 'greater_than', 'equal')
                - frame_width: 图片宽度（像素）

        Returns:
            匹配的检测结果列表
        """
        threshold = config.get('threshold', 0.3)
        operator = config.get('operator', 'greater_than')
        frame_width = config.get('frame_width', 1920)

        results = []
        for det_a in detections_a:
            width_a = get_box_width(det_a['box'])
            ratio = width_a / frame_width if frame_width > 0 else 0
            if measurements is not None:
                measurements.record(ratio)

            matched = False
            if operator == 'less_than':
                matched = ratio < threshold
            elif operator == 'greater_than':
                matched = ratio > threshold
            elif operator == 'equal':
                matched = abs(ratio - threshold) < 0.01

            if matched:
                results.append({
                    'object_a': det_a,
                    'ratio': ratio,
                    'threshold': threshold,
                    'matched': True,
                    'function': 'width_ratio_frame',
                    'alert_message': f"检测框宽度占图片 {ratio*100:.1f}%"
                })

        return results

    @staticmethod
    def area_ratio_frame(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        """
        检测框面积占图片面积的比例

        Args:
            detections_a: 检测结果列表
            detections_b: 未使用（保持接口一致性）
            config: 配置字典，需包含：
                - threshold: 阈值（0-1之间的比例）
                - operator: 运算符 ('less_than', 'greater_than', 'equal')
                - frame_width: 图片宽度（像素）
                - frame_height: 图片高度（像素）

        Returns:
            匹配的检测结果列表
        """
        threshold = config.get('threshold', 0.1)
        operator = config.get('operator', 'greater_than')
        frame_width = config.get('frame_width', 1920)
        frame_height = config.get('frame_height', 1080)

        frame_area = frame_width * frame_height
        results = []

        for det_a in detections_a:
            area_a = get_box_area(det_a['box'])
            ratio = area_a / frame_area if frame_area > 0 else 0
            if measurements is not None:
                measurements.record(ratio)

            matched = False
            if operator == 'less_than':
                matched = ratio < threshold
            elif operator == 'greater_than':
                matched = ratio > threshold
            elif operator == 'equal':
                matched = abs(ratio - threshold) < 0.01

            if matched:
                results.append({
                    'object_a': det_a,
                    'ratio': ratio,
                    'threshold': threshold,
                    'matched': True,
                    'function': 'area_ratio_frame',
                    'alert_message': f"检测框面积占图片 {ratio*100:.1f}%"
                })

        return results

    @staticmethod
    def size_absolute(
        detections_a: List[Dict],
        detections_b: List[Dict],
        config: Dict,
        *,
        measurements: Optional[FunctionMeasurements] = None,
    ) -> List[Dict]:
        """
        检测框绝对尺寸检测（高度、宽度或面积的绝对像素值）

        Args:
            detections_a: 检测结果列表
            detections_b: 未使用（保持接口一致性）
            config: 配置字典，需包含：
                - dimension: 维度类型 ('height', 'width', 'area')
                - threshold: 阈值（像素值）
                - operator: 运算符 ('less_than', 'greater_than', 'equal')

        Returns:
            匹配的检测结果列表
        """
        dimension = config.get('dimension', 'height')
        threshold = config.get('threshold', 200.0)
        operator = config.get('operator', 'greater_than')

        results = []
        for det_a in detections_a:
            box = det_a['box']

            if dimension == 'height':
                value = get_box_height(box)
                unit = '像素高'
            elif dimension == 'width':
                value = get_box_width(box)
                unit = '像素宽'
            elif dimension == 'area':
                value = get_box_area(box)
                unit = '平方像素'
            else:
                continue

            if measurements is not None:
                measurements.record(value)

            matched = False
            if operator == 'less_than':
                matched = value < threshold
            elif operator == 'greater_than':
                matched = value > threshold
            elif operator == 'equal':
                matched = abs(value - threshold) < 1.0

            if matched:
                results.append({
                    'object_a': det_a,
                    'value': value,
                    'threshold': threshold,
                    'matched': True,
                    'function': 'size_absolute',
                    'dimension': dimension,
                    'alert_message': f"检测框{dimension}为 {value:.0f}{unit}"
                })

        return results


BUILTIN_FUNCTIONS = {
    'area_ratio': BuiltinFunction.area_ratio,
    'height_ratio': BuiltinFunction.height_ratio,
    'width_ratio': BuiltinFunction.width_ratio,
    'iou_check': BuiltinFunction.iou_check,
    'distance_check': BuiltinFunction.distance_check,
    'height_ratio_frame': BuiltinFunction.height_ratio_frame,
    'width_ratio_frame': BuiltinFunction.width_ratio_frame,
    'area_ratio_frame': BuiltinFunction.area_ratio_frame,
    'size_absolute': BuiltinFunction.size_absolute,
}

