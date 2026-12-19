"""高峰工作量滑窗及车辆整数配额。"""
from types import SimpleNamespace
import unittest

from planner import peak_parking


def job(y, arrival, distance=10):
    return SimpleNamespace(pick=(0, y), drop=(distance, y), arrive=arrival)


class PeakParkingTests(unittest.TestCase):
    def test_heavy_batch_wins_and_off_peak_station_keeps_one_vehicle(self):
        tasks = [job(1, 0)] * 3 + [job(2, 60, 100), job(3, 60, 100)]
        result = peak_parking(tasks, 9, 60)
        self.assertEqual(result, {(0, 1): 1, (0, 2): 4, (0, 3): 4})
        self.assertEqual(result, peak_parking(reversed(tasks), 9, 60))

    def test_left_endpoint_excluded_and_equal_peaks_choose_earliest(self):
        tasks = [job(2, 10), job(1, 0)]
        self.assertEqual(peak_parking(tasks, 6, 10), {(0, 1): 5, (0, 2): 1})
        self.assertEqual(peak_parking(tasks, 6, 11), {(0, 1): 3, (0, 2): 3})

    def test_cumulative_rounding_does_not_concentrate_remainder(self):
        tasks = [job(y, 0) for y in range(6)]
        self.assertEqual(list(peak_parking(tasks, 15, 30).values()), [3, 2] * 3)

    def test_fleet_conservation_and_station_floor(self):
        tasks = [job(y, y * 10, y ** 2) for y in range(9)]
        for window in (1, 21, 90):
            for size in range(1, 36):
                quota = peak_parking(tasks, size, window)
                self.assertEqual(sum(quota.values()), size)
                self.assertEqual(len(quota), len(tasks))
                self.assertGreaterEqual(min(quota.values()), int(size >= len(tasks)))

    def test_empty_input_and_invalid_window(self):
        self.assertEqual(peak_parking([], 10, 60), {})
        with self.assertRaises(ValueError):
            peak_parking([job(0, 0)], 1, 0)
