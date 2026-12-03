import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np

from app.core.algorithm import BaseAlgorithm


def test_models_with_same_default_label_contribute_to_merged_detection(monkeypatch):
    ultralytics = ModuleType('ultralytics')
    ultralytics.YOLO = object
    monkeypatch.setitem(sys.modules, 'ultralytics', ultralytics)
    script_path = Path(__file__).resolve().parents[1] / 'app/user_scripts/templates/yolo_detector.py'
    script = runpy.run_path(str(script_path))
    schema = script['SCRIPT_METADATA']['config_schema']['models']['item_schema']
    label_template = schema['label_name']['default']
    assert label_template == ' {class}'

    def model_stage(class_name):
        box = SimpleNamespace(xyxy=np.array([[4, 4, 20, 20]]), conf=[0.9], cls=[0])
        prediction = SimpleNamespace(boxes=[box], names=[class_name])

        def predict(*args, **kwargs):
            return [prediction]

        return {'model': SimpleNamespace(predict=predict), 'config': {'label_name': label_template}}

    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    state = {'models': [model_stage('person'), model_stage('helmet')]}
    result = script['process'](frame, {}, state=state, pixel_format='rgb24')
    detections = BaseAlgorithm.normalize_detection_results(result['detections'])

    assert len(detections) == 1
    assert detections[0]['label_name'] == ' person/helmet'
    assert [stage['label_name'] for stage in detections[0]['stages']] == [' person', ' helmet']
