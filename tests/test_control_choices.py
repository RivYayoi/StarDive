from types import SimpleNamespace


from freefall.server.controls import read_controls


def row(n, name, role="AXButton", **kw):
    return dict(n=n, role=role, title=name, id=f"c{n}", x=20 + n * 100, y=80, w=70, h=30, **kw)


def table(*rows):
    return read_controls(
        dict(frame=[800, 600], elements=list(rows), controls_table="ui_fixture"),
        SimpleNamespace(width=800, height=600, seq=8),
    )


def test_scoped_control_proof():
    assert table(row(1, "设置")).frame_seq == 8
    assert not table(row(1, "设置", secure=True))
    assert not read_controls(
        dict(frame=[800, 600], controls_table="other", elements=[row(1, "设置")]),
        SimpleNamespace(width=800, height=600, seq=8),
    )
    assert not read_controls(
        dict(frame=[800, 600], controls_table="ui_a", elements=[row(1, "设置")]),
        SimpleNamespace(width=801, height=600, seq=8),
    )
