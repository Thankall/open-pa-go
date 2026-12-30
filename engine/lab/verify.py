"""PA 0.2: isolated design probes. No host, user files, network, or model."""
import sqlite3
import sys
import unicodedata
import unittest


def normalize(text):
    return unicodedata.normalize('NFC', text).casefold().strip()


class Contract(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE facts(space TEXT NOT NULL, topic TEXT NOT NULL, name TEXT NOT NULL,
              body TEXT, rev INTEGER NOT NULL, state TEXT NOT NULL, expires INTEGER,
              PRIMARY KEY(space,topic,name));
            CREATE TABLE turns(space TEXT, host TEXT, session TEXT, seq INTEGER,
              PRIMARY KEY(space,host,session,seq));
            CREATE TABLE deliveries(rule TEXT, rev INTEGER, occurrence TEXT, outcome TEXT,
              PRIMARY KEY(rule,rev,occurrence));
        ''')
        self.db.executemany('INSERT INTO facts VALUES (?,?,?,?,1,?,?)', [
            ('a','common','style','先列成本','active',None),
            ('a','p','power','下次讨论手机耗电情况','active',None),
            ('a','q','power','耗电-其他项目','active',None),
            ('b','common','power','耗电-其他空间','active',None),
            ('a','common','guess','耗电-猜测','pending',None),
            ('a','common','old','耗电-过期','active',100),
            ('a','common','secret','耗电-隐私','local_only',None),
        ])
        self.db.commit()

    def recall(self, query, space='a', topic='p', now=100):
        needle = normalize(query)
        if not space or not needle:
            return []
        rows = self.db.execute('''SELECT body FROM facts WHERE space=? AND topic IN (?, 'common')
            AND state='active' AND (expires IS NULL OR expires>?) ORDER BY name''',
            (space,topic,now))
        return [body for (body,) in rows if needle in normalize(body)][:4]

    def test_scope(self):
        self.assertEqual(self.recall('耗电'), ['下次讨论手机耗电情况'])
        self.assertEqual(self.recall('成本',topic='q'), ['先列成本'])
        self.assertEqual(self.recall('耗电',space=''), [])
        self.assertEqual(self.recall('   '), [])

    def test_fts_probe(self):
        for tokenizer in ('unicode61','trigram'):
            try:
                self.db.execute(f'CREATE VIRTUAL TABLE t_{tokenizer} USING fts5(body,tokenize="{tokenizer}")')
            except sqlite3.OperationalError as exc:
                self.skipTest(str(exc))
            self.db.execute(f'INSERT INTO t_{tokenizer} VALUES (?)', ('下次讨论手机耗电情况',))
            counts = [self.db.execute(f'SELECT count(*) FROM t_{tokenizer} WHERE body MATCH ?',
                                      (q,)).fetchone()[0] for q in ('耗电','手机耗电')]
            print(tokenizer, counts)
        for q in ('耗电','手机耗电'):
            self.assertEqual(self.recall(q), ['下次讨论手机耗电情况'])

    def test_stale_writer(self):
        sql = "UPDATE facts SET body=?, rev=rev+1 WHERE space='a' AND topic='common' AND name='style' AND rev=?"
        self.assertEqual(self.db.execute(sql, ('先列隐私影响',1)).rowcount, 1)
        self.assertEqual(self.db.execute(sql, ('先列体积',1)).rowcount, 0)
        self.assertEqual(self.recall('成本'), [])
        self.assertEqual(self.recall('隐私'), ['先列隐私影响'])

    def test_turn_key_and_rollback(self):
        sql = 'INSERT INTO turns VALUES (?,?,?,?) ON CONFLICT DO NOTHING'
        key = ('a','host','one',12)
        with self.assertRaises(RuntimeError), self.db:
            self.db.execute(sql,key)
            raise RuntimeError('injected fault')
        self.assertEqual(self.db.execute(sql,key).rowcount, 1)
        self.assertEqual(self.db.execute(sql,key).rowcount, 0)
        self.assertEqual(self.db.execute(sql,('a','host','two',12)).rowcount, 1)

    def test_unknown_delivery_is_not_retried(self):
        sql = "INSERT INTO deliveries VALUES (?,?,?,'unknown') ON CONFLICT DO NOTHING"
        key = ('watch',2,'version-5')
        self.assertEqual(self.db.execute(sql,key).rowcount, 1)
        self.assertEqual(self.db.execute(sql,key).rowcount, 0)
        self.assertEqual(self.db.execute('SELECT outcome FROM deliveries').fetchall(), [('unknown',)])

    def test_snapshot(self):
        dest = sqlite3.connect(':memory:')
        self.addCleanup(dest.close)
        self.db.backup(dest)
        self.assertEqual(dest.execute('PRAGMA integrity_check').fetchone(), ('ok',))
        query = 'SELECT * FROM facts ORDER BY space,topic,name'
        self.assertEqual(dest.execute(query).fetchall(),self.db.execute(query).fetchall())
        self.db.execute("DELETE FROM facts WHERE space='a'")
        self.assertEqual(dest.execute("SELECT count(*) FROM facts WHERE space='a'").fetchone(),(6,))


if __name__ == '__main__':
    print('Python',sys.version.split()[0],'SQLite',sqlite3.sqlite_version)
    unittest.main(verbosity=2)
