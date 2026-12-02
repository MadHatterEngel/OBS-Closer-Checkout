from components import _apply_chunk


def make_chunk(batch_id, seq, items, done=False):
    return {
        "protocol": "chunked_v1",
        "batch_id": batch_id,
        "seq": seq,
        "items": items,
        "done": done,
    }


def test_apply_chunk_legacy_list_passthrough():
    state = {}
    photos, needs_ack = _apply_chunk(state, "k", ["data:image/jpeg;base64,abc"])
    assert photos == ["data:image/jpeg;base64,abc"]
    assert needs_ack is False


def test_apply_chunk_reassembles_multi_chunk_and_split_large_photo():
    state = {}
    key = "_buf"

    # Chunk 0: small photo 0 + first half of big photo 1
    c0 = make_chunk("b1", 0, [
        {"photo_index": 0, "part_index": 0, "total_parts": 1, "data": "DATA0"},
        {"photo_index": 1, "part_index": 0, "total_parts": 2, "data": "BIG_PART_A_"},
    ], done=False)
    photos, needs_ack = _apply_chunk(state, key, c0)
    assert photos is None and needs_ack is True
    assert state[key]["last_seq"] == 0

    # Duplicate delivery of seq 0 (during ack rerun) is ignored without another rerun
    photos, needs_ack = _apply_chunk(state, key, c0)
    assert photos is None and needs_ack is False

    # Chunk 1: second half of big photo 1 + photo 2 (done=True)
    c1 = make_chunk("b1", 1, [
        {"photo_index": 1, "part_index": 1, "total_parts": 2, "data": "BIG_PART_B"},
        {"photo_index": 2, "part_index": 0, "total_parts": 1, "data": "DATA2"},
    ], done=True)
    photos, needs_ack = _apply_chunk(state, key, c1)
    assert needs_ack is False
    assert photos == ["DATA0", "BIG_PART_A_BIG_PART_B", "DATA2"]
    assert state[key]["parts"] == {}  # intermediate parts freed

    # Subsequent reruns for the same completed batch keep returning the result (for dialogs)
    photos_again, needs_ack = _apply_chunk(state, key, c1)
    assert photos_again == ["DATA0", "BIG_PART_A_BIG_PART_B", "DATA2"]
    assert needs_ack is False


def test_apply_chunk_new_batch_id_resets_buffer():
    state = {}
    key = "_buf"

    c_old = make_chunk("b1", 0, [{"photo_index": 0, "part_index": 0, "total_parts": 1, "data": "OLD"}], done=True)
    assert _apply_chunk(state, key, c_old) == (["OLD"], False)

    c_new = make_chunk("b2", 0, [{"photo_index": 0, "part_index": 0, "total_parts": 1, "data": "NEW"}], done=True)
    assert _apply_chunk(state, key, c_new) == (["NEW"], False)
