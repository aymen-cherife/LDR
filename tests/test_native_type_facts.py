"""Fallback type names use the reader's watcher without keeping classes alive."""
import gc
import weakref
from unittest.mock import patch

from test_native_v2 import native
from ldr import native_bridge as bridge, fingerprint as fp


def test_native_type_epoch_observes_class_edit():
    module = native()
    class Item: pass
    module._watch_type(Item)
    before = module._type_epoch()
    Item.__module__ = 'changed'
    assert module._type_epoch() > before


def test_fallback_type_identity_is_cached_and_invalidated():
    module = native()
    fallback = bridge.Fallback(module)
    class Item: pass
    original = fp.type_identity
    with patch.object(fp, 'type_identity', wraps=original) as inspected:
        first = fallback.type_identity(Item)
        assert fallback.type_identity(Item) == first
        assert inspected.call_count == 1
        Item.__module__ = 'changed'
        assert fallback.type_identity(Item) != first
        assert inspected.call_count == 2


def test_fallback_type_names_do_not_keep_class_alive():
    fallback = bridge.Fallback(native())
    class Item: pass
    address = id(Item)
    reference = weakref.ref(Item)
    fallback.type_identity(Item)
    del Item
    gc.collect()
    assert reference() is None
    assert address not in fallback._type_names


def test_type_edit_cannot_cache_an_old_walk_snapshot_for_the_next_walk():
    from ldr import structure
    fallback = bridge.Fallback(native())
    class Item: pass
    with structure.inspection():
        structure._namespace(Item)
        Item.__module__ = 'changed'
        assert fallback.type_identity(Item) == 'changed.' + Item.__qualname__
    assert fallback.type_identity(Item) == fp.type_identity(Item)
