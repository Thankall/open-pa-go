"""Reproducible synthetic recall evaluation; no access to user config or vault."""
import json
import os
from pathlib import Path
import select
import statistics
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
import vault


def timed(fn):
    start = time.perf_counter()
    result = fn()
    return result, (time.perf_counter()-start) * 1000


def benchmark(home):
    os.environ.update(HOME=str(home), XDG_CONFIG_HOME=str(home/'cfg'))
    root = home/'synthetic'
    vault.initialize('local', root)
    vault.bind('local', root)
    cases = {'short':[], 'phrase':[], 'expanded':[]}
    with core.transaction(now=100) as store:
        # Bulk-create independent rows, not a quadratic loop through the CLI deduper.
        for i in range(10000):
            key = f'{i:016x}'
            label = chr(0x4e00+i//100) + chr(0x5400+i%100)
            phrase = f'第{i}号样本的{label}归档卡片'
            other = i % 10 == 9
            store.rows[key] = dict(id=key, kind='knowledge', text=phrase, topic='hidden' if other else 'demo',
                                   state='active', revision=1, created=100, updated=100, source='lab')
            if i % 100 == 8:
                cases['short'].append((key,label,[]))
                cases['phrase'].append((key,phrase,[]))
                cases['expanded'].append((key,f'编号{i}的索引',[label]))
            if other:
                store.rows[key]['text'] += ' 隔离测试 ' + chr(0x4e00+i//100) + chr(0x5408)
        store.dirty = True
    def cold():
        with core.transaction(now=101) as store:
            return store.context(cases['short'][0][1], 'demo')
    result = {'records':10000, 'bytes':(root/'records.json').stat().st_size,
              'cold_transaction_ms':[round(timed(cold)[1],2) for _ in range(3)]}
    def command():
        cli = Path(__file__).resolve().parents[2]/'pa.py'
        key, query, _ = cases['short'][0]
        answer = subprocess.check_output([sys.executable,'-I','-B',cli,'context','--topic','demo',
                                          '--query',query], cwd=home, timeout=10)
        assert json.loads(answer)['items'][0]['id'] == key
    result['cold_cli_ms'] = [round(timed(command)[1],2) for _ in range(5)]
    cli = Path(__file__).resolve().parents[2]/'pa.py'
    before = (root/'records.json').read_bytes()
    request = dict(private=True,source='human',topic='demo',space=core.bound()['space_id'],interactive=True)
    with subprocess.Popen([sys.executable,'-I','-S','-B',cli,'bridge','--stream'], cwd=home,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE) as proc:
        def exchange(**args):
            proc.stdin.write(json.dumps({**request,**args}).encode()+b'\n')
            proc.stdin.flush()
            if os.name == 'posix' and not select.select([proc.stdout],[],[],10)[0]:
                proc.kill()
                raise TimeoutError('synthetic bridge did not respond')
            return json.loads(proc.stdout.readline(65537))
        result['pipe_open_resume_ms'] = round(timed(lambda: exchange(phase='resume'))[1],2)
        samples = []
        for key,query,_ in cases['short'][:20]:
            res,ms = timed(lambda: exchange(phase='before',event=key,user=query))
            assert res['read_only'] and res['items'][0]['id'] == key and not res['continuity']['needs_check']
            samples.append(ms)
        proc.stdin.close()
        assert proc.wait(timeout=10)==0
        result['pipe_readonly_p95_ms'] = round(statistics.quantiles(samples,n=100,method='inclusive')[94],2)
        result['pipe_over_150ms'] = sum(ms>150 for ms in samples)
    assert before == (root/'records.json').read_bytes()
    with core.transaction(now=101) as store:
        _, elapsed = timed(lambda: store.context(cases['short'][0][1], 'demo'))
        result['first_query_ms'] = round(elapsed, 2)
        _, elapsed = timed(lambda: store.context(cases['short'][0][1], 'demo'))
        result['index_build_query_ms'] = round(elapsed, 2)
        for name, rows in cases.items():
            hits = leaks = 0
            latency = []
            for key, q, expand in rows:
                response, ms = timed(lambda: store.context(q, 'demo', expand))
                latency.append(ms)
                ids = [r['id'] for r in response['items']]
                hits += key in ids
                leaks += sum(store.rows[k]['topic'] != 'demo' for k in ids)
                assert len(ids) <= 4 and sum(len(r['text']) for r in response['items']) <= 1200
            result[name] = dict(hits=hits, queries=len(rows), leaks=leaks,
                                p95_ms=round(statistics.quantiles(latency, n=100, method='inclusive')[94],2))
            assert hits >= 95 and not leaks, result
        assert not store.context('隔离测试','demo')['items']
    return result


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(benchmark(Path(folder).resolve()), indent=2))
