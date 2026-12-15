import copy
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import dispatch_guard as guard


class AccessConflictPropertyTests(unittest.TestCase):
    def test_shared_file_conflicts_match_inode_oracle(self):
        seed = 20261214
        rng = random.Random(seed)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            files = []
            for index in range(8):
                original = root / f'contract-{index}-é.txt'
                alias = root / f'alias-{index}-β.txt'
                original.write_text('synthetic', encoding='utf-8')
                os.link(original, alias)
                files.extend([str(original), str(alias)])
            # A physical-file oracle is independent of the guard's path folding
            # and ancestor comparisons. This domain contains regular files only.
            identities = {name: (os.stat(name).st_dev, os.stat(name).st_ino) for name in files}

            def physical(names):
                return {identities[name] for name in names}

            for modes in ((True, True), (True, False), (False, True)):
                for sample in range(64):
                    plans = []
                    for shared in modes:
                        writes = rng.sample(files, rng.randrange(4))
                        plan = {'writes': writes}
                        if shared:
                            plan.update(access_mode=guard.SHARED_READ,
                                        reads=rng.sample(files, rng.randrange(4)))
                        plans.append(plan)
                    left, right = plans
                    lr = physical(left.get('reads', []))
                    lw = physical(left['writes'])
                    rr = physical(right.get('reads', []))
                    rw = physical(right['writes'])
                    expected = bool((lw & (rr | rw)) or (lr & rw))
                    before = copy.deepcopy(plans)
                    with self.subTest(seed=seed, modes=modes, sample=sample):
                        self.assertEqual(guard.access_conflict(left, right), expected)
                        self.assertEqual(guard.access_conflict(right, left), expected)
                        self.assertEqual(plans, before)


if __name__ == '__main__':
    unittest.main()
