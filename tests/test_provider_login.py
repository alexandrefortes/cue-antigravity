import asyncio
from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from cue.controller import Controller
from cue.provider_login import FOLDERS, TOKEN, sync


class ProviderHome(unittest.TestCase):
    def test_models_and_provider_mount_only_checkout_home(self):
        checkout, account = 'a' * 24, 'b' * 24
        controller = Controller({'runtime_id': checkout, 'account': account, 'personal': True,
                                 'project': 'c' * 24, 'provider': 'registered', 'target': {'source':'/checkout'}})
        with ExitStack() as mocks:
            mocks.enter_context(patch('cue.controller.private_profile', side_effect=lambda i, **_: 'cue-' + i))
            phase = mocks.enter_context(patch.object(controller, 'sync_login'))
            run = mocks.enter_context(patch('cue.controller.docker', return_value='model\tModel'))
            self.assertEqual(controller.models()[0]['model'], 'model')
            self.assertIn('cue-' + checkout + ':/home/agent', run.call_args.args)
            self.assertNotIn('cue-' + account + ':/home/agent', run.call_args.args)
            create = mocks.enter_context(patch.object(controller, 'create', return_value='cid'))
            mocks.enter_context(patch.object(controller, 'settings_mount', return_value='immutable-policy'))
            mocks.enter_context(patch('asyncio.create_subprocess_exec', new_callable=AsyncMock))
            asyncio.run(controller.provider('d' * 32))
            self.assertIn('cue-' + checkout + ':/home/agent', create.call_args.args[2])
            self.assertNotIn('cue-' + account + ':/home/agent', create.call_args.args[2])
            self.assertIn('immutable-policy', create.call_args.args[2])
            self.assertEqual([c.args[0] for c in phase.call_args_list], ['prepare', 'finish', 'prepare'])

    @unittest.skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0, 'Linux helper container runs as root')
    def test_renewal_cas_recovery_and_private_home(self):
        with tempfile.TemporaryDirectory() as work:
            account, a, b = [Path(work) / n for n in ('account', 'A', 'B')]
            aid, bid = 'a' * 24, 'b' * 24
            for area in (account, a, b):
                area.mkdir()
            def credential(area):
                return area.joinpath(*FOLDERS, TOKEN)
            def renew(area, value):
                dest = credential(area)
                tmp = dest.with_name('cli-rename')
                tmp.write_bytes(value)
                os.replace(tmp, dest)
            sync(aid, 'prepare', account, a)  # synthetic provider without login
            source = credential(account)
            source.parent.mkdir(parents=True)
            (source.parent / 'conversations').mkdir()
            (source.parent / 'conversations' / 'private').write_text('private')
            renew(account, b'synthetic-initial')
            sync(aid, 'prepare', account, a)
            sync(bid, 'prepare', account, b)
            self.assertFalse((credential(a).parent / 'conversations').exists())
            self.assertFalse((credential(b).parent / 'conversations').exists())
            renew(a, b'synthetic-new-A')
            renew(b, b'synthetic-new-B')
            sync(aid, 'prepare', account, a)  # recover missed finish after service termination
            sync(bid, 'finish', account, b)   # stale branch cannot overwrite new account token
            self.assertEqual(source.read_bytes(), b'synthetic-new-A')
            sync(bid, 'prepare', account, b)
            self.assertEqual(credential(b).read_bytes(), b'synthetic-new-A')
            source.unlink()
            sync(aid, 'prepare', account, a)
            self.assertFalse(credential(a).exists())
            self.assertFalse(source.exists())
            credential(a).symlink_to(credential(b))
            with self.assertRaises(OSError):
                sync(aid, 'prepare', account, a)
            self.assertEqual(credential(b).read_bytes(), b'synthetic-new-A')


if __name__ == '__main__':
    unittest.main()
