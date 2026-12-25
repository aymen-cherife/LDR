"""Frame metadata never stops at the removed focused-run index limit."""
from ldr.cli import _failure_index
from ldr.node import Node


def test_failure_index_contains_every_frame():
    nodes = [Node(name='f', frame_id=f'app.py:f#{n}') for n in range(5001)]
    index = _failure_index(nodes)
    assert len(index['frames']) == index['total'] == 5001
    assert index['truncated'] is False
