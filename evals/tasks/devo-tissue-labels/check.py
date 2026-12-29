import unittest

from src.epic_preprocess import lineage_parent


def make_map(fates):
    from src.cell_fate import CellFateMap  # is not there at the start

    return CellFateMap(fates)


class Check(unittest.TestCase):
    def expect(self, fates, **expected):
        cells = make_map(fates)
        self.assertEqual({name: cells.resolve(name) for name in expected}, expected)

    def test_a_terminal_cell_has_its_own_tissue(self):
        self.expect({"ABala": "neuron", "ABalp": "muscle"}, ABala="neuron", ABalp="muscle")

    def test_other_cells_have_the_tissue_of_most_descendants(self):
        fates = {"ABala": "neuron", "ABalpa": "neuron", "ABalpp": "neuron", "ABara": "muscle"}
        self.expect(fates, ABalp="neuron", ABal="neuron", ABar="muscle", ABa="neuron", AB="neuron")

    def test_they_have_to_agree(self):
        # 3 of 5 are 60 %, 1 of 2 and 4 of 7 are less.
        exactly = {"Eala": "gut", "Ealp": "gut", "Eara": "gut", "Earp": "skin", "Epl": "glia"}
        self.expect(exactly, E="gut", Ear="mixed", Eal="gut")
        less = exactly | {"Epra": "gut", "Eprp": "skin"}
        self.expect(less, E="mixed", Epr="mixed", Ep="mixed", Ea="gut")

    def test_early_cells_have_their_real_descendants(self):
        fates = {"MSaa": "pharynx", "MSap": "pharynx", "MSp": "pharynx", "Ea": "gut", "Ep": "gut"}
        fates |= {"Ca": "skin", "Cp": "skin", "Da": "muscle", "Z2": "germline", "Z3": "germline"}
        self.expect(fates, MS="pharynx", E="gut", EMS="pharynx", C="skin", D="muscle", P4="germline")
        self.expect(fates, P3="germline", P2="mixed", P1="mixed", P0="mixed")
        gut = {"Ea": "gut", "Ep": "gut", "ABa": "neuron"}
        self.expect(gut, EMS="gut", P1="gut", P0="gut", AB="neuron")

    def test_without_descendants_the_nearest_ancestor_counts(self):
        fates = {"ABala": "neuron", "ABalpa": "muscle", "ABalpp": "muscle", "ABara": "skin"}
        fates |= {"ABarp": "skin", "Ea": "gut", "MSa": "pharynx"}
        self.expect(fates, ABalaa="neuron", ABalapp="neuron", ABalpap="muscle", ABarapl="skin")
        self.expect(fates, ABp="mixed", Epl="gut", MSpp="pharynx")
        # The nearest one is above the first division of an early cell.
        self.expect(fates, Capa="mixed", Dp="mixed", Z2="mixed")
        self.expect({"Ea": "gut", "Ep": "gut"}, MSpa="gut", Ca="gut", ABpl="gut", P4="gut")

    def test_other_names_are_unknown(self):
        fates = {"ABala": "neuron", "Ea": "gut"}
        self.expect(fates, XYZ="unknown", hyp7="unknown")
        self.expect({}, ABala="unknown", P0="unknown")

    def test_blanks_do_not_matter(self):
        cells = make_map({"AB plapaaaapp": "neuron", " MSaap": "muscle"})
        for name in ("ABplapaaaapp", "AB plapaaaapp", " AB plap", "ABplap"):
            self.assertEqual(cells.resolve(name), "neuron", name)
        self.assertEqual(cells.resolve("MS aap"), "muscle")

    def test_names_with_a_dot_do_not_count(self):
        fates = {"P4.aa": "skin", "P4.ap": "skin", "ABala.a": "skin", "ABala.p": "skin", "Z2": "germline"}
        self.expect(fates | {"ABalp": "neuron"}, ABal="neuron", ABala="neuron", P4="germline")
        cells = make_map({"P9.aapa": "skin", "ABala": "neuron"})
        self.assertEqual([cells.resolve(name) for name in ("P9.aapa", "ABala.a")], ["unknown"] * 2)

    def test_the_lineage_stays(self):
        found = [lineage_parent(cell) for cell in ("ABal", "MS", "E", "Z3", "MSa", "P0")]
        self.assertEqual(found, ["ABa", "EMS", "EMS", "P4", "MS", None])


if __name__ == "__main__":
    unittest.main()
