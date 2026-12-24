import unittest
from unittest.mock import Mock
from app.services.publication_identity import anchors, supported, supplement, excerpt_items, continuation_rows

class IdentityTest(unittest.TestCase):
    def test_long_ordered_anchors_only(self):
        rows=[(i, "발언 번호 %s 국회 다음 연도의 예산에 관해서 확인을 요청합니다." % i) for i in range(8)]
        self.assertTrue(supported(anchors(rows, rows),continuation=True))
        self.assertFalse(supported(anchors(rows[::-1], rows),continuation=False))
        self.assertFalse(supported(anchors(rows, rows + rows),continuation=False))
        self.assertFalse(supported(anchors(rows[:2], rows),continuation=False))
        self.assertFalse(supported(anchors(rows[:4], rows),continuation=True))
        self.assertFalse(anchors([(1,"질의하겠습니다")],[(2,"질의하겠습니다")]))

    def test_ambiguous_and_unsupported_skip(self):
        c=Mock()
        self.assertEqual(supplement(c,1,"법제사법위원회","전체회의"),([],0))
        c.execute.assert_not_called()
        c.execute.return_value.fetchall.return_value=[("a",),("b",)]
        self.assertEqual(supplement(c,1,"법제사법위원회","국정감사"),([],0))
        self.assertEqual(supplement(c,1,"본회의","제1차"),([],0))
        self.assertEqual(excerpt_items(c,1,[{"revision_ids":["invalid"]}]),[])

    def test_ordinary_publications_preserve_all_rows(self):
        c=Mock()
        c.execute.return_value.fetchone.return_value=None
        rows=[{"utterance_id":"1"}]
        self.assertIs(continuation_rows(c,1,2,rows),rows)
