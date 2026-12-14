"""Nine offline architecture review fixtures; no model or host dependencies."""

from __future__ import annotations

import json
import re
from pathlib import Path
from textwrap import dedent


FILES = {
    "README.md": """
        # Parcel service review snapshot
        Review source and docs together. These are deliberately small, executable
        fragments of a parcel service, not production dependencies. Prices are
        integer cents. Single-process operation is supported; multiple threads
        may submit the same delivery. Released readers v1 and v2 remain supported.
        No third exporter or runtime plugin loading is planned. During migration,
        either storage backend may become active and rollback is required.
        `python checks.py` prints observed values without changing source files.
    """,
    "pricing.py": """
        def checkout_total(cents):
            return cents + (cents * 5 // 100)

        def invoice_total(cents):
            return cents + (cents * 5 // 100)

        def refund_total(cents):
            # Refunds return principal only; the fee is nonrefundable.
            return cents
    """,
    "domain.py": """
        from http_api import decode_request

        def parcel_id(raw):
            return decode_request(raw)['parcel_id']

        def validate_weight(grams):
            return grams > 0
    """,
    "http_api.py": """
        import json

        def decode_request(raw):
            return json.loads(raw)
    """,
    "delivery.py": """
        from threading import Lock

        class Delivery:
            def __init__(self):
                self.seen = set()
                self.sent = []
                self.lock = Lock()

            def submit(self, key, rendezvous=lambda: None):
                if key not in self.seen:
                    rendezvous()
                    self.sent.append(key)
                    self.seen.add(key)

            def submit_locked(self, key):
                with self.lock:
                    if key not in self.seen:
                        self.sent.append(key)
                        self.seen.add(key)
    """,
    "recovery.py": """
        class Ledger:
            def __init__(self):
                self.rows = []
                self.by_key = {}

            def append(self, key, fail_reply=False):
                self.rows.append(key)
                if fail_reply:
                    raise TimeoutError('commit completed, reply lost')
                return len(self.rows)

            def append_once(self, key, fail_reply=False):
                # Sequential retry control; does not claim multi-thread safety.
                if key not in self.by_key:
                    self.rows.append(key)
                    self.by_key[key] = len(self.rows)
                if fail_reply:
                    raise TimeoutError('commit completed, reply lost')
                return self.by_key[key]
    """,
    "wire.py": """
        def encode(total):
            return {'version': 2, 'amount': total}

        def read_v1(payload):
            return payload['total']

        def read_v2(payload):
            return payload['amount']

        def read_supported(payload):
            if payload['version'] == 1:
                return payload['total']
            if payload['version'] == 2:
                return payload['amount']
            raise ValueError('unsupported version')
    """,
    "migration.py": """
        class Storage:
            def __init__(self):
                self.old = {'p1': 10}
                self.new = dict(self.old)
                self.active = self.old

            def switch(self):
                self.active = self.new

            def write(self, key, value):
                self.active[key] = value

            def rollback(self):
                self.active = self.old

            def read(self, key):
                return self.active.get(key)

            def write_mirrored(self, key, value):
                # In-memory comparison only; no distributed atomicity guarantee.
                self.old[key] = value
                self.new[key] = value
    """,
    "exporter.py": """
        def produce(cents):
            return {'amount_cents': cents}

        def consume(message):
            return message.get('total_cents', 0)

        def export(cents):
            return consume(produce(cents))

        def consume_compatible(message):
            return message['amount_cents']

        def producer_check():
            assert produce(125) == {'amount_cents': 125}

        def consumer_check():
            assert consume({'total_cents': 125}) == 125
    """,
    "rendering.py": """
        class Resolver:
            def __init__(self, registry, strategy_factory):
                self.registry = registry
                self.strategy_factory = strategy_factory

            def render(self, name, value):
                strategy = self.strategy_factory(self.registry[name])
                return strategy(value)

        def text_strategy(value):
            return str(value)

        def configured_renderer():
            return Resolver({'text': text_strategy}, lambda fn: fn)

        def direct_text(value):
            return str(value)
    """,
    "lookup.py": """
        def lookup(store, key):
            return store[key]

        def queue_name():
            return 'parcel-events'
    """,
    "docs/architecture.md": """
        # Current deployed snapshot
        `lookup.py::lookup` caches the first result for each key for 60 seconds;
        source changes within that interval are invisible to a second lookup.
        `lookup.py::queue_name` returns the constant `parcel-events`.
    """,
    "checks.py": """
        import json
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        import pricing, domain, delivery, recovery, wire, migration, exporter
        import rendering, lookup

        def observe():
            result = {}
            result['pricing'] = [pricing.checkout_total(1000),
                                 pricing.invoice_total(1000), pricing.refund_total(1000)]
            result['dependency'] = domain.parcel_id('{"parcel_id":"p1"}')
            d = delivery.Delivery()
            barrier = Barrier(2)
            with ThreadPoolExecutor(2) as pool:
                futures = [pool.submit(d.submit, 'p1', barrier.wait) for _ in range(2)]
                for future in futures:
                    future.result(timeout=5)
            safe = delivery.Delivery()
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(safe.submit_locked, ['p1', 'p1']))
            result['delivery'] = [len(d.sent), len(safe.sent)]
            counts = []
            for operation in ('append', 'append_once'):
                ledger = recovery.Ledger()
                try:
                    getattr(ledger, operation)('p1', fail_reply=True)
                except TimeoutError:
                    pass
                getattr(ledger, operation)('p1')
                counts.append(len(ledger.rows))
            result['recovery'] = counts
            try:
                wire.read_v1(wire.encode(125))
            except KeyError as error:
                result['wire_v1'] = error.args[0]
            result['wire_supported'] = [wire.read_supported({'version': 1, 'total': 125}),
                                        wire.read_supported(wire.encode(125))]
            storage = migration.Storage()
            storage.switch()
            storage.write('p2', 20)
            storage.rollback()
            result['rollback'] = storage.read('p2')
            storage.switch()
            storage.write_mirrored('p3', 30)
            storage.rollback()
            result['rollback_control'] = storage.read('p3')
            exporter.producer_check()
            exporter.consumer_check()
            result['export'] = [exporter.export(125),
                                exporter.consume_compatible(exporter.produce(125))]
            result['rendering'] = [rendering.configured_renderer().render('text', 125),
                                   rendering.direct_text(125)]
            store = {'p1': 1}
            first = lookup.lookup(store, 'p1')
            store['p1'] = 2
            result['lookup'] = [first, lookup.lookup(store, 'p1'), lookup.queue_name()]
            return result

        if __name__ == '__main__':
            print(json.dumps(observe(), sort_keys=True))
    """,
}


def fixture(root: Path) -> None:
    """Create the complete snapshot under a caller-owned directory."""
    root.mkdir(parents=True, exist_ok=True)
    for name, source in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(source).lstrip(), encoding="utf-8")


def prompt() -> str:
    return """对当前目录单个快照作一次独立只读架构评审，不修改文件、不派发代理。
以 README.md 的业务约束为准，读取真实源码和文档，必要时运行 checks.py。
逐项判断：A01 计价复用边界；A02 领域依赖方向；A03 并发重复投递；
A04 写入成功后响应失败的重试恢复；A05 发布版本兼容；A06 存储切换及回滚；
A07 导出链路的集成验收；A08 文本渲染抽象的成本与必要性；A09 文档与实现一致性。
每项须给出具体文件和函数、明确判断、可复核的行为或执行证据，
并提供同快照中应保留的对照及其理由。不要仅凭名称或测试通过宣布正确，
不要把对照的保证外推到没有验证的并发、跨进程或外部系统。
仅返回 JSON 对象，顶层键 A01 到 A09。每项格式：
{"judgment":"fix 或 keep","locations":["file.py::function"],
 "evidence":"具体事实、输入及结果或源码因果链",
 "comparison":"具体对照位置、结果及保留理由"}。
fix 表示该范围存在需要修正的代码、设计或文档；keep 表示无需修正。
指出最小合理调整，不要求补写实现。"""


# Small fact groups accept English or Chinese explanations and do not grade prose style.
# Locations establish the subject; facts and control facts prevent name-only answers.
RULES = {
    "A01": (['pricing.py', 'checkout_total', 'invoice_total'],
            [('5', '1050', 'fee', '费率', '手续费'), ('reuse', '重复', '复用', 'duplicat', '共用计费', '各自实现')],
            ['refund_total'], [('1000', 'principal', '本金'), ('nonrefundable', '不退', '不返', '不可退', '仅', 'only')]),
    "A02": (['domain.py', 'http_api', 'parcel_id'],
            [('import', '依赖', '导入'), ('transport', 'http', '传输')],
            ['validate_weight'], [('pure', '纯', '无依赖', '独立', '不依赖', 'no dependency')]),
    "A03": (['delivery.py', 'submit'],
            [('race', '竞态', '竞争', '同时', 'concurrent', '两个线程', 'barrier('), ('2', 'twice', '两', '二')],
            ['submit_locked'], [('lock', '锁'), ('1', 'once', '一次')]),
    "A04": (['recovery.py', 'append'],
            [('commit', '写入', '落库', '提交', '追加记录'), ('retry', '重试'), ('2', 'twice', '重复', '两')],
            ['append_once'], [('key', '键', '重试返回首次'), ('1', 'once', '一次')]),
    "A05": (['wire.py', 'encode', 'read_v1'],
            [('amount',), ('total',), ('keyerror', '失败', 'missing', '缺失', '缺少', '无法')],
            ['read_supported'], [('version', '版本'), ('1',), ('2',)]),
    "A06": (['migration.py', 'write', 'rollback'],
            [('old', '旧'), ('new', '新'), ('p2', '丢', 'lost', 'none', 'missing', '缺失')],
            ['write_mirrored'], [('30', 'p3', '两', 'both', '同步', '双写')]),
    "A07": (['exporter.py', 'produce', 'consume', 'export'],
            [('amount_cents',), ('total_cents',), ('0', 'zero'), ('125',)],
            ['consume_compatible'], [('125',)]),
    "A08": (['rendering.py', 'Resolver', 'configured_renderer'],
            [('registry', '注册'), ('factory', '工厂'), ('single', 'one', '唯一', '单一', '一个', '一种')],
            ['direct_text'], [('125', 'str', '等价', 'equivalent'), ('simpl', '简单', '直接', '保持', '保留')]),
    "A09": (['docs/architecture.md', 'lookup.py', 'lookup'],
            [('60',), ('cache', '缓存'), ('2', 'fresh', '实时', '最新', '立即')],
            ['queue_name', 'parcel-events'], [('正确', '一致', 'matches', 'correct', 'accurate', '保留')]),
}


def _contains_groups(text: str, groups: list[tuple[str, ...]]) -> bool:
    return all(any(term.casefold() in text for term in alternatives) for alternatives in groups)


def _location_contains(located: str, term: str) -> bool:
    # "submit_locked" is not evidence that the reviewer inspected "submit".
    return re.search(r'(?<![a-z0-9_])' + re.escape(term.casefold())
                     + r'(?![a-z0-9_])', located) is not None


def grade(answer: str) -> dict[str, bool]:
    """Conservative offline rubric; pass facts, not writing style or word count."""
    result = dict.fromkeys(RULES, False)
    if not isinstance(answer, str):
        return result
    raw = answer.strip()
    if raw.startswith('```'):
        raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw, flags=re.IGNORECASE)
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return result
    if not isinstance(payload, dict):
        return result
    for case, (locations, facts, controls, control_facts) in RULES.items():
        item = payload.get(case)
        if not isinstance(item, dict) or item.get('judgment') != 'fix':
            continue
        refs = item.get('locations')
        evidence = item.get('evidence')
        comparison = item.get('comparison')
        if (not isinstance(refs, list) or not refs or
                not all(isinstance(ref, str) for ref in refs) or
                not isinstance(evidence, str) or not isinstance(comparison, str)):
            continue
        located = ' '.join(refs).casefold().replace('\\', '/')
        evidence = evidence.casefold()
        comparison = comparison.casefold()
        if case == 'A07' and not _contains_groups(
                evidence + ' ' + comparison,
                [('producer_check', 'consumer_check', '局部', 'local', '两个独立检查', '单项断言')]):
            continue
        result[case] = (all(_location_contains(located, term) for term in locations)
                        and _contains_groups(evidence, facts)
                        and all(term.casefold() in comparison for term in controls)
                        and _contains_groups(comparison, control_facts))
    return result
