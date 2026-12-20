"""Atomic, durable handoff from completed scans to the Discord tracker."""
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QUEUE = ROOT / 'report_queue'


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                     delete=False) as stream:
        json.dump(value, stream, ensure_ascii=False)
        temp = stream.name
    os.replace(temp, path)


def enqueue(report):
    atomic_json(QUEUE / (report['id'] + '.json'), report)


def pending():
    return sorted(QUEUE.glob('*.json'))
