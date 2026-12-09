"""Testes unitários para o motor seguro de avaliação da Mini Calculadora."""

from __future__ import annotations

import unittest

from mdnotes.calculator import CalcError, evaluate_expression, format_bases, normalize_expression


class CalculatorEngineTests(unittest.TestCase):
    def test_basic_arithmetic_and_prompt_examples(self) -> None:
        r1 = evaluate_expression("(1024 * 8) / 2")
        self.assertTrue(r1.is_integer)
        self.assertEqual(r1.value, 4096)
        self.assertEqual(r1.formatted, "4096")
        self.assertEqual(r1.bin_str, "0b1000000000000")
        self.assertEqual(r1.hex_str, "0x1000")

        r2 = evaluate_expression("2^10")
        self.assertEqual(r2.value, 1024)
        self.assertEqual(r2.bin_str, "0b10000000000")
        self.assertEqual(r2.hex_str, "0x400")

        r3 = evaluate_expression("2**10")
        self.assertEqual(r3.value, 1024)

        r4 = evaluate_expression("0xFF + 10")
        self.assertEqual(r4.value, 265)
        self.assertEqual(r4.bin_str, "0b100001001")
        self.assertEqual(r4.hex_str, "0x109")

        r5 = evaluate_expression("0b1010 * 2")
        self.assertEqual(r5.value, 20)
        self.assertEqual(r5.bin_str, "0b10100")
        self.assertEqual(r5.hex_str, "0x14")

    def test_visual_symbols_and_decimal_comma(self) -> None:
        self.assertEqual(evaluate_expression("12 × 3 − 6 ÷ 2").value, 33)
        r_float = evaluate_expression("3,5 * 2")
        self.assertTrue(r_float.is_integer)
        self.assertEqual(r_float.value, 7)

        r_dec = evaluate_expression("0.1 + 0.2")
        self.assertFalse(r_dec.is_integer)
        self.assertEqual(r_dec.formatted, "0.3")
        self.assertIsNone(r_dec.bin_str)
        self.assertIsNone(r_dec.hex_str)

    def test_bitwise_operations_and_precedence(self) -> None:
        self.assertEqual(evaluate_expression("0xFF AND 0x0F").value, 15)
        self.assertEqual(evaluate_expression("0b1010 and 0b1100").value, 8)
        self.assertEqual(evaluate_expression("0xF0 OR 0x0F").value, 255)
        self.assertEqual(evaluate_expression("0b1100 XOR 0b1010").value, 6)
        self.assertEqual(evaluate_expression("1 << 8").value, 256)
        self.assertEqual(evaluate_expression("1024 >> 3").value, 128)
        self.assertEqual(evaluate_expression("0xFF & 0x0F").value, 15)
        self.assertEqual(evaluate_expression("0xF0 | 0x0F").value, 255)
        self.assertEqual(evaluate_expression("NOT 0").value, -1)
        self.assertEqual(evaluate_expression("~0").value, -1)
        # '^' é exponenciação e 'XOR' é ou-exclusivo bitwise
        self.assertEqual(evaluate_expression("2 ^ 3 XOR 1").value, 9)
        # Resultado inteiro de divisão pode alimentar operação bitwise
        self.assertEqual(evaluate_expression("(16 / 2) << 1").value, 16)

    def test_negative_and_zero_base_formatting(self) -> None:
        self.assertEqual(format_bases(0), ("0b0", "0x0"))
        self.assertEqual(format_bases(255), ("0b11111111", "0xFF"))
        self.assertEqual(format_bases(-10), ("-0b1010", "-0xA"))

        r_neg = evaluate_expression("-0xA")
        self.assertEqual(r_neg.value, -10)
        self.assertEqual(r_neg.bin_str, "-0b1010")
        self.assertEqual(r_neg.hex_str, "-0xA")

    def test_safe_math_helpers(self) -> None:
        self.assertEqual(evaluate_expression("sqrt(144)").value, 12)
        self.assertEqual(evaluate_expression("log2(1024)").value, 10)
        self.assertEqual(evaluate_expression("abs(-42)").value, 42)
        self.assertFalse(evaluate_expression("pi").is_integer)

    def test_scientific_functions_constants_and_angle_modes(self) -> None:
        import math

        # Radianos por padrão
        self.assertEqual(evaluate_expression("sin(pi / 2)").value, 1)
        self.assertEqual(evaluate_expression("sin(π / 2)").value, 1)
        self.assertEqual(evaluate_expression("cos(0)").value, 1)
        self.assertEqual(evaluate_expression("cos(π)").value, -1)
        self.assertAlmostEqual(evaluate_expression("tan(π / 4)").value, 1.0, places=12)
        self.assertAlmostEqual(evaluate_expression("2π").value, 2 * math.pi, places=12)

        # Modo graus (DEG)
        self.assertAlmostEqual(evaluate_expression("sin(30)", angle_mode="deg").value, 0.5, places=12)
        self.assertEqual(evaluate_expression("sin(30)", angle_mode="deg").formatted, "0.5")
        self.assertEqual(evaluate_expression("sin(90)", angle_mode="deg").value, 1)
        self.assertEqual(evaluate_expression("sin(180)", angle_mode="deg").value, 0)
        self.assertEqual(evaluate_expression("cos(90)", angle_mode="deg").value, 0)
        self.assertAlmostEqual(evaluate_expression("cos(60)", angle_mode="deg").value, 0.5, places=12)
        self.assertEqual(evaluate_expression("tan(0)", angle_mode="deg").value, 0)
        self.assertAlmostEqual(evaluate_expression("tan(45)", angle_mode="deg").value, 1.0, places=12)
        with self.assertRaises(CalcError):
            evaluate_expression("tan(90)", angle_mode="deg")

        # Logaritmos, Euler, raiz quadrada visual e fatorial pós-fixo
        self.assertEqual(evaluate_expression("log(1000)").value, 3)
        self.assertEqual(evaluate_expression("ln(e)").value, 1)
        self.assertEqual(evaluate_expression("ln(e^3)").value, 3)
        self.assertAlmostEqual(evaluate_expression("e").value, math.e, places=12)
        self.assertEqual(evaluate_expression("√(81)").value, 9)
        self.assertEqual(evaluate_expression("√81").value, 9)
        self.assertEqual(evaluate_expression("√√16").value, 2)
        self.assertEqual(evaluate_expression("2√9").value, 6)
        self.assertEqual(evaluate_expression("√(3^2 + 4^2)").value, 5)

        self.assertEqual(evaluate_expression("0!").value, 1)
        self.assertEqual(evaluate_expression("5!").value, 120)
        self.assertEqual(evaluate_expression("(3 + 2)!").value, 120)
        self.assertEqual(evaluate_expression("3!!").value, 720)
        self.assertEqual(evaluate_expression("-5!").value, -120)
        self.assertEqual(evaluate_expression("2^3!").value, 64)
        self.assertEqual(evaluate_expression("√16!").value, 24)
        self.assertEqual(evaluate_expression("10! / (7! * 3!)").value, 120)
        self.assertEqual(evaluate_expression("factorial(6)").value, 720)

        # Preserva literais hexadecimais com 'E' e notação científica com 'e'
        self.assertEqual(evaluate_expression("0x1E").value, 30)
        self.assertEqual(evaluate_expression("1e3").value, 1000)

    def test_security_and_error_guards(self) -> None:
        bad_expressions = [
            "",
            "   ",
            "10 / 0",
            "10 // 0",
            "10 % 0",
            "0 ^ -1",
            "(-4) ^ 0.5",
            "3.5 AND 1",
            "1 << -1",
            "1 << 5000",
            "2 ^ 5000",
            "10 ** 100000",
            "__import__('os').system('echo hi')",
            "(lambda: 1)()",
            "open('/etc/passwd')",
            "[1, 2, 3]",
            "'texto'",
            "True + 1",
            "sqrt(-1)",
            "√(-9)",
            "log(0)",
            "log(-10)",
            "ln(0)",
            "ln(-1)",
            "(-5)!",
            "3.5!",
            "200!",
            "!",
            "√",
            "1 + (2 *",
            "a" * 300,
        ]
        for expr in bad_expressions:
            with self.subTest(expr=expr):
                with self.assertRaises(CalcError):
                    evaluate_expression(expr)
        with self.assertRaises(CalcError):
            evaluate_expression("sin(1)", angle_mode="grad")

    def test_normalize_preserves_hex_literals(self) -> None:
        self.assertEqual(normalize_expression("0xFF + 0x0A"), "0xFF + 0x0A")
        self.assertEqual(normalize_expression("2^8 XOR 0x0F"), "2**8 ^ 0x0F")

    def test_widget_chained_calculation_preserves_float_precision(self) -> None:
        import tempfile
        from pathlib import Path

        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication

        from mdnotes.calculator_widget import StudyCalculatorWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            settings = QSettings(str(Path(tmp) / "calc.ini"), QSettings.Format.IniFormat)
            calc = StudyCalculatorWidget(settings=settings)
            try:
                calc.display.setText("1 / 3")
                first = calc.evaluate()
                self.assertIsNotNone(first)
                self.assertEqual(calc.display.text(), "0.333333333333")

                # Encadeia * 3: deve usar o float bruto interno e resultar em 1 exato
                calc._on_token_clicked("*")
                calc._on_token_clicked("3")
                second = calc.evaluate()
                self.assertIsNotNone(second)
                assert second is not None
                self.assertEqual(second.value, 1)
                self.assertEqual(calc.display.text(), "1")
            finally:
                calc.close()
                calc.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
