# -*- coding: utf-8 -*-
from __future__ import annotations

import unittest

from charging import ChargingBay
from charge_queue import QueueError, StationQueue


class StationQueueTests(unittest.TestCase):
    def setUp(self):
        self.bay = ChargingBay("E1", (10, 10), ((10, 11), (11, 11)),
                               ((10, 9), (9, 10)))
        self.q = StationQueue(self.bay)

    def test_same_second_vehicle_id_orders_fifo(self):
        v2 = self.q.join("AGV002", 2000, 10)
        v1 = self.q.join("AGV001", 2000, 10)
        self.assertEqual(v1.slot, 1)
        self.assertEqual(v2.slot, 2)
        self.assertTrue(self.q.can_start("AGV001", 20))
        self.assertFalse(self.q.can_start("AGV002", 20))
        with self.assertRaises(QueueError):
            self.q.start("AGV002", 20)

    def test_must_be_full_before_leave_and_next_can_start(self):
        self.q.join("V1", 1000, 1)
        self.q.join("V2", 1000, 2)
        self.q.start("V1", 2)
        with self.assertRaises(QueueError):
            self.q.finish("V1", 3)
        self.q.add_energy("V1", 14400, 14400)
        self.q.finish("V1", 100)
        self.q.advance_waiting()
        self.assertTrue(self.q.can_start("V2", 101))

    def test_capacity_and_duplicate_rejected(self):
        self.q.join("V1", 1, 1)
        self.q.join("V2", 1, 2)
        with self.assertRaisesRegex(QueueError, "等待格已满"):
            self.q.join("V3", 1, 3)
        self.assertNotIn("V3", self.q.vehicles)
        self.assertNotIn("V3", self.q.order)
        with self.assertRaises(QueueError):
            self.q.join("V1", 1, 4)

    def test_rejected_join_is_atomic_and_later_retry_can_succeed(self):
        self.q.join("V1", 1000, 1)
        self.q.join("V2", 1000, 2)
        before_slots = {v: entry.slot for v, entry in self.q.vehicles.items()}
        with self.assertRaises(QueueError):
            self.q.join("V3", 1000, 3)
        self.assertEqual(set(self.q.vehicles), {"V1", "V2"})
        self.assertEqual(self.q.order, ["V1", "V2"])
        self.assertEqual({v: e.slot for v, e in self.q.vehicles.items()},
                         before_slots)

        # V1 开始充电后腾出一个显式等待格；先前被拒绝的 V3 可重新申请，
        # 且仍排在 V2 之后，不会因失败记录获得错误顺序。
        self.q.start("V1", 4)
        self.q.join("V3", 1000, 5)
        self.assertEqual(self.q.vehicles["V2"].slot, 1)
        self.assertEqual(self.q.vehicles["V3"].slot, 2)
        self.assertFalse(self.q.can_start("V3", 6))

    def test_custom_capacity_cannot_leave_partial_entry_when_waits_exceeded(self):
        q = StationQueue(self.bay, capacity=99)
        q.join("V1", 1000, 1)
        q.join("V2", 1000, 1)
        for vehicle in ("V3", "V4"):
            with self.assertRaisesRegex(QueueError, "等待格已满"):
                q.join(vehicle, 1000, 1)
            self.assertNotIn(vehicle, q.vehicles)
            self.assertNotIn(vehicle, q.order)


if __name__ == "__main__":
    unittest.main(verbosity=2)
