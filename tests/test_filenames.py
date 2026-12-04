"""Pruebas del manejo de nombres y rutas entre Windows y Linux.

Ejecutar:  python -m pytest tests
"""
from pathlib import Path

from shared.filenames import safe_join, sanitize_filename, unique_path


def test_quita_rutas_linux_y_windows():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename(r"C:\Windows\System32\cmd.exe") == "cmd.exe"
    assert sanitize_filename(r"..\..\secreto.txt") == "secreto.txt"


def test_caracteres_prohibidos_en_windows():
    assert sanitize_filename('reporte: "final"?.txt') == "reporte_ _final__.txt"
    assert sanitize_filename("a<b>c|d*e.txt") == "a_b_c_d_e.txt"


def test_nombres_reservados_de_windows():
    assert sanitize_filename("CON") == "_CON"
    assert sanitize_filename("nul.txt") == "_nul.txt"
    assert sanitize_filename("com1.log") == "_com1.log"
    assert sanitize_filename("console.txt") == "console.txt"  # no es reservado


def test_puntos_y_espacios_finales():
    assert sanitize_filename("archivo. . ") == "archivo"
    assert sanitize_filename("..") == "archivo"
    assert sanitize_filename("") == "archivo"


def test_nombres_largos():
    name = "x" * 300 + ".pdf"
    out = sanitize_filename(name)
    assert len(out) <= 200 and out.endswith(".pdf")


def test_safe_join_bloquea_path_traversal(tmp_path: Path):
    assert safe_join(tmp_path, "../fuera.txt") is None
    assert safe_join(tmp_path, "/etc/passwd") is None
    assert safe_join(tmp_path, "dentro.txt") == (tmp_path / "dentro.txt").resolve()


def test_unique_path_no_sobrescribe(tmp_path: Path):
    (tmp_path / "a.txt").write_text("1")
    (tmp_path / "a (1).txt").write_text("2")
    assert unique_path(tmp_path, "a.txt").name == "a (2).txt"
    assert unique_path(tmp_path, "b.txt").name == "b.txt"
