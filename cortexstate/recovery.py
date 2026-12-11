"""Synthetic local SQLite restore drill. Never opens an operator/customer database."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from .memory import Memory,Scope,Conflict
from .learning import LearningLedger


def _copy(source,destination):
    """New private destination only; preserve existing files on any failure."""
    source,destination=Path(source),Path(destination)
    if not source.is_file() or source.is_symlink():raise ValueError('Regular source database required')
    with destination.open('xb'):
        pass
    destination.chmod(0o600)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as src:
            with closing(sqlite3.connect(destination)) as dst:
                src.backup(dst,pages=64)
                if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                    raise ValueError('Restored database integrity check failed')
    except Exception:
        destination.unlink(missing_ok=True)
        raise


def run_drill():
    """Exercise snapshot, restore, scope and approval invariants on disposable data."""
    with tempfile.TemporaryDirectory(prefix='cortexstate-restore-') as temporary:
        root=Path(temporary);source=root/'source.db';backup=root/'backup.db';restored=root/'restored.db'
        memory=Memory(source);scope=Scope('fixture-team','fixture-user');other=Scope('other-team','fixture-user')
        fact=memory.add('Private restore fixture',scope=scope)
        memory.add('Other tenant fixture',scope=other)
        ledger=LearningLedger(memory,separate_duties=True)
        exp=ledger.record(scope=scope,task='fixture',outcome='success',summary='Verified fixture outcome',consent=True)
        candidate=ledger.propose(scope=scope,evidence_ids=[exp['id']],content='Fixture approved lesson')
        score=dict(suite='fixture',evaluator='fixture',total=10,baseline_passed=8,candidate_passed=9,
                   safety_regressions=0,baseline_tokens=10,candidate_tokens=10,baseline_latency_ms=1,
                   candidate_latency_ms=1,heldout=True,principal='fixture-evaluator')
        ledger.evaluate(candidate['id'],scope=scope,**score)
        ledger.promote(candidate['id'],scope=scope,approved_by='fixture-approver',principal='fixture-approver')
        pending=ledger.propose(scope=scope,evidence_ids=[exp['id']],content='Pending fixture lesson')
        ledger.evaluate(pending['id'],scope=scope,**score)
        _copy(source,backup)
        later=memory.add('Written after the snapshot',scope=scope)
        _copy(backup,restored)
        copy=Memory(restored);restored_ledger=LearningLedger(copy,separate_duties=True)
        with closing(sqlite3.connect(restored)) as db:
            integrity=db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
        ids={item['id'] for item in copy.list(scope=scope)}
        checks={'consistent_snapshot':later['id'] not in ids and fact['id'] in ids,
                'integrity':integrity,
                'scoped_memory':copy.get(fact['id'],scope=scope)['text']=='Private restore fixture'
                                and fact['id'] not in {item['id'] for item in copy.list(scope=other)}}
        lesson=restored_ledger.get_candidate(candidate['id'],scope=scope)
        checks['approval_attribution']=(lesson['approved_principal']=='fixture-approver'
                and lesson['evaluation']['principal']=='fixture-evaluator' and lesson['status']=='promoted')
        try:
            restored_ledger.promote(pending['id'],scope=scope,approved_by='fixture-evaluator',principal='fixture-evaluator')
        except Conflict:
            checks['separation_of_duties']=True
        else:
            checks['separation_of_duties']=False
        return {'schema_version':1,'kind':'synthetic_local_restore_drill',
                'passed':all(checks.values()),'checks':checks}


def main():
    report=run_drill()
    print(json.dumps(report,sort_keys=True))
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
