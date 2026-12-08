import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import panel_access as panel

GUARD='''table inet amnezia_legacy_relay {
 chain input_guard {
  type filter hook input priority -10; policy accept;
  iifname "xui-awg1" counter drop
 }
}
'''


class PanelAccessTests(unittest.TestCase):
    def test_guard_update_is_idempotent_and_preserves_input_drop(self):
        new=panel.render_guard(GUARD,'8.8.8.8','192.168.0.2')
        self.assertEqual(new,panel.render_guard(new,'8.8.8.8','192.168.0.2'))
        self.assertIn('iifname "xui-awg1" counter drop',new)
        self.assertIn('ip daddr 8.8.8.8 tcp dport 2444',new)
        self.assertIn('dnat ip to 192.168.0.2:2444',new)
        self.assertNotIn('dport 22',new)

    def database(self, path):
        with sqlite3.connect(path) as db:
            db.execute('create table settings(key text,value text)')
            db.executemany('insert into settings values(?,?)', [('webPort','2053'),('webBasePath','/old/'),('webCertFile','/unchanged/cert')])
            db.execute('create table customers(data text)')
            db.execute('insert into customers values(?)',('fixture-only-customer-and-login',))

    def test_existing_database_changes_only_port_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);dbpath=root/'panel.db';self.database(dbpath)
            with patch.object(panel,'DATABASE',dbpath),patch.object(panel,'run') as restart:
                self.assertTrue(panel.normalize_panel(root))
                self.assertFalse(panel.normalize_panel(root))
                restart.assert_called_once_with('systemctl','restart','x-ui.service')
            with sqlite3.connect(dbpath) as db:
                self.assertEqual(dict(db.execute('select * from settings')),{'webPort':'2444','webBasePath':'/','webCertFile':'/unchanged/cert'})
                self.assertEqual(db.execute('select data from customers').fetchone()[0],'fixture-only-customer-and-login')
            self.assertTrue((root/'panel.before.db').is_file())

    def test_restart_failure_restores_old_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);dbpath=root/'panel.db';self.database(dbpath)
            with patch.object(panel,'DATABASE',dbpath),patch.object(panel,'run',side_effect=[RuntimeError('test restart failure'),None]):
                with self.assertRaises(RuntimeError):panel.normalize_panel(root)
            with sqlite3.connect(dbpath) as db:
                values=dict(db.execute('select * from settings'))
            self.assertEqual(values['webPort'],'2053');self.assertEqual(values['webBasePath'],'/old/')
