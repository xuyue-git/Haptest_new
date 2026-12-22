"""Evidence and binding validation for bounded native consistency reports."""
from pathlib import Path
import re
from .portal_three import ROLES, _sha, _read
from .pipeline import IGNORED_SOURCE_NAMES, tree_hashes

MODE = 'three-device-consistency'
SCOPE = '真实API21手机、平板和2in1的动态一致性探索；仅覆盖实际观测状态，跳过未知或破坏性操作，不代表完整应用测试。'
ROOT = Path(__file__).resolve().parents[1]


def artifact(directory, value, suffix=None):
    if not isinstance(value, str) or not value:
        raise ValueError('缺少原始证据路径')
    path = (directory / value).resolve()
    if not path.is_relative_to(directory.resolve()) or not path.is_file() or (suffix and path.suffix.lower() != suffix):
        raise ValueError('原始证据不存在或路径无效')
    return path


def validate_complete_report(report, directory, returncode):
    directory = Path(directory)
    from .consistency_discovery import validate_plan, compare_checkpoint
    from .portal_application import read_hap
    if (report.get('protocol_version') != 'dynamic-native-v1' or not report.get('finished_at')
            or report.get('verdict') not in ('passed', 'failed') or report.get('origin') != 'live-native'
            or report.get('generation_requests') != 0
            or any(report.get(key) is not True for key in ('source_unchanged','hap_unchanged','frozen_tests_unchanged','adapter_unchanged'))):
        raise ValueError('动态原生报告未完成或保护检查失败')
    baseline = _read(directory.parent / 'consistency-build.json')
    if (any(report.get(key) != baseline.get(key) for key in ('source','source_hashes','hap_sha256'))
            or not report.get('source_hashes')
            or tree_hashes(Path(report['source']), IGNORED_SOURCE_NAMES) != report['source_hashes']
            or _sha(Path(report['hap'])) != report['hap_sha256']):
        raise ValueError('源码或HAP与构建基线不符')
    compiled = read_hap(Path(report['hap']))
    if any(compiled.get(key) != report.get('application',{}).get(key) for key in ('bundle','module','ability')):
        raise ValueError('报告应用身份与实际HAP不符')
    plan = _read(artifact(directory, 'plan.json'))
    if plan.get('digest') != report.get('plan_sha256'):
        raise ValueError('冻结计划摘要不符')
    validate_plan(plan)
    mode = report.get('execution_mode', 'parallel')
    if mode not in ('parallel','sequential') or mode != plan.get('execution_mode','parallel'):
        raise ValueError('采集方式与冻结计划不符')
    replay = report.get('plan_mode') == 'replay'
    if replay and report.get('replay_origin') != {key:plan.get(key) for key in ('source_hashes','hap_sha256')}:
        raise ValueError('复测缺少原检查计划的发现基线绑定')
    for key in (('adapter_hashes',) if replay else ('source_hashes','hap_sha256','adapter_hashes')):
        if plan.get(key) != report.get(key):
            raise ValueError('冻结计划与运行绑定不符')
    expected_adapters = {'scripts/consistency_dynamic.py','haprepair/portal_application.py','haprepair/consistency_discovery.py',
                         'haprepair/native_scope.py'}
    if mode == 'sequential':
        expected_adapters.update(('haprepair/portal_sequential.py','haprepair/portal_three_start.py','haprepair/portal_three.py'))
    hashes = report.get('adapter_hashes', {})
    if set(hashes) != expected_adapters or any(_sha(ROOT / path) != digest for path,digest in hashes.items()):
        raise ValueError('执行适配器已变化或缺少绑定')
    frozen = report.get('frozen_test_hashes', {})
    expected_frozen = {'scripts/consistency_harmony_joplin.py','tests/test_harmony_joplin.py','docs/testing-first-20261018/harmony-business-contract.md','haprepair/devices.py','haprepair/evidence.py','haprepair/pipeline.py','scripts/stage6_native_qualify.py'}
    if set(frozen) != expected_frozen or any(not (ROOT / path).resolve().is_relative_to(ROOT) or _sha(ROOT / path) != digest for path,digest in frozen.items()):
        raise ValueError('冻结测试绑定无效')
    evidence_hashes = report.get('evidence_hashes', {})
    if not evidence_hashes or any(_sha(artifact(directory,path)) != digest for path,digest in evidence_hashes.items()):
        raise ValueError('原始证据哈希不符')
    if mode == 'sequential':
        from datetime import datetime
        collection = report.get('collection', {})
        sessions = collection.get('sessions')
        if (collection.get('mode') != mode or collection.get('simultaneous') is not False
                or collection.get('currentRole') is not None or not isinstance(sessions,list)
                or not sessions or len(sessions) % 3 or len(sessions) > 12 or len(set(sessions)) != len(sessions)):
            raise ValueError('逐台采集生命周期不完整')
        previous = None
        for index, relative in enumerate(sessions):
            role = ROLES[index % 3]
            expected = f'sessions/{index//3+1:03}-{role}/closed.json'
            startup = expected.removesuffix('closed.json') + 'startup.json'
            if relative != expected or relative not in evidence_hashes or startup not in evidence_hashes:
                raise ValueError('逐台关闭记录缺少绑定')
            closed, started = _read(artifact(directory,relative,'.json')), _read(artifact(directory,startup,'.json'))
            device = started.get('devices',{}).get(role,{})
            if (closed.get('role') != role or closed.get('closed') is not True or started.get('ready') is not True
                    or set(started.get('devices',{})) != {role} or device.get('reused') is not False
                    or type(closed.get('pid')) is not int or closed['pid'] != device.get('pid')):
                raise ValueError('逐台实例未确认由本轮启动并关闭')
            begin = datetime.fromisoformat(started['startedAt'])
            end = datetime.fromisoformat(closed['finishedAt'])
            if begin.tzinfo is None or end.tzinfo is None or end < begin or (previous is not None and begin < previous):
                raise ValueError('逐台实例时间重叠或关闭顺序无效')
            previous = end
        if previous > datetime.fromisoformat(report['finished_at']):
            raise ValueError('报告完成时间早于逐台实例关闭')
    identities, devices = report.get('device_identities',{}), report.get('devices',{})
    if set(identities) != set(ROLES) or set(devices) != set(ROLES):
        raise ValueError('缺少三端身份与观测')
    targets = []
    for role in ROLES:
        identity, device = identities[role], devices[role]
        target = identity.get('target')
        if (str(identity.get('api')) != '21' or identity.get('deviceType') != role
                or not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,5}',target or '') or device.get('target') != target or not device.get('actions')):
            raise ValueError('设备身份或动作不完整')
        for value in [device.get('final_screenshot'), *device.get('screenshots',[])]:
            image = artifact(directory, value, '.png')
            if value not in evidence_hashes or not image.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'):
                raise ValueError('设备截图未绑定或不是PNG')
        targets.append(target)
    checks, checkpoints = report.get('checks'), report.get('checkpoints')
    if not isinstance(report.get('coverage'),dict) or report.get('application',{}).get('bundle') != plan.get('bundle'):
        raise ValueError('缺少实际探索范围或应用绑定')
    if isinstance(checkpoints,list) and [p.get('id') for p in checkpoints] != [p.get('id') for p in plan['checkpoints']]:
        raise ValueError('检查点与冻结计划不符')
    if len(set(targets)) != 3 or not isinstance(checks,list) or not checks or not isinstance(checkpoints,list) or not checkpoints:
        raise ValueError('动态检查或检查点为空')
    recomputed = []
    for checkpoint, point in zip(checkpoints, plan['checkpoints']):
        if any(checkpoint.get(key) != point.get(key) for key in ('id','label','path','check_ids')):
            raise ValueError('实际检查点与冻结计划不符')
        observations = checkpoint.get('observations',{})
        if set(observations) != set(ROLES) or not checkpoint.get('checks'):
            raise ValueError('检查点缺少三端观测或检查')
        for role, observation in observations.items():
            if (observation.get('foreground_verified') is not True
                    or observation.get('bundle') != report['application']['bundle']
                    or observation.get('target') != identities[role]['target'] or observation.get('role') != role):
                raise ValueError('观测缺少实际前台应用与设备身份')
            for key in ('screenshot','evidence'):
                value = observation.get(key)
                path = artifact(directory,value,'.png' if key == 'screenshot' else '.json')
                if value not in evidence_hashes:
                    raise ValueError('观测证据缺少哈希绑定')
                if key == 'screenshot' and not path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'):
                    raise ValueError('原始截图不是PNG')
                if key == 'evidence':
                    if _read(path) != observation:
                        raise ValueError('报告观测与原始观测文件不符')
                    native = path.with_name('native.json').relative_to(directory.resolve()).as_posix()
                    if native not in evidence_hashes:
                        raise ValueError('原始层级缺少哈希绑定')
                    from .evidence import import_haptest
                    from .native_scope import scope_application
                    raw = _read(artifact(directory,native,'.json'))
                    scoped = scope_application(raw, import_haptest(raw, 'independent-validation'), report['application']['bundle'])
                    if any(observation.get(field) != scoped.get(field) for field in
                           ('nodes','viewport','window_focused','window_scope','platform_chrome_exclusions')):
                        raise ValueError('应用观测范围与原始层级独立重算不符')
        actual = compare_checkpoint(checkpoint['label'], observations)
        if (checkpoint.get('check_ids') != [row['id'] for row in actual]
                or checkpoint['checks'] != actual or any(row['status'] not in ('passed','failed') for row in actual)):
            raise ValueError('动态检查与独立重算结果不符或无法比较')
        recomputed.extend(actual)
    if checks != recomputed or len({row['id'] for row in checks}) != len(checks):
        raise ValueError('动态检查汇总与独立重算结果不符')
    verdict = 'failed' if any(c['status'] == 'failed' for c in checks) else 'passed'
    if report['verdict'] != verdict or returncode != (1 if verdict == 'failed' else 0):
        raise ValueError('实际检查与结论不符')


def finish_values(run, returncode):
    directory = Path(run['output']) / 'consistency'
    report = {}
    try:
        report = _read(directory / 'report.json')
        validate_complete_report(report,directory,returncode)
        message = '动态探索已结束，请审阅实际覆盖范围与三端差异；未执行模型请求。'
        from .layout_report import write_layout_report
        try: write_layout_report(directory)
        except (OSError, ValueError, KeyError, TypeError) as error: message += '布局检查未完成：' + str(error)
        return dict(phase='awaiting_review',isActive=False,verdict=report['verdict'],reportSha256=_sha(directory / 'report.json'),stageMessage=message)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        detail = report.get('error') if isinstance(report, dict) else None
        reason = detail[:2000] + '；保护校验：' + str(error) if isinstance(detail, str) and detail else str(error)
        return dict(phase='error',isActive=False,reportSha256=None,stageMessage='动态观测不完整或无法比较：' + reason)


def public_values(run):
    directory = Path(run['output']) / 'consistency'
    values = dict(testMode=MODE,scope=SCOPE,executionMode=run.get('executionMode','parallel'),threeDevices={},steps=[],checks=[],coverage={},canApprove=False,canImportResponse=False,canRetryModel=False)
    if not (directory / 'report.json').is_file():
        return values
    report = _read(directory / 'report.json')
    prefix = f'/artifacts/{run["id"]}/consistency/'
    values.update(checks=report.get('checks',[]),coverage=report.get('coverage',{}),verdict=report.get('verdict'),
                  executionMode=report.get('execution_mode','parallel'),collection=report.get('collection',{}),
                  reportUrl=prefix+'report.html' if (directory/'report.html').is_file() else None,
                  planUrl=prefix+'plan.json' if (directory/'plan.json').is_file() else None)
    if (directory / 'layout.json').is_file():
        layout = _read(directory / 'layout.json')
        if layout.get('report_sha256') == _sha(directory / 'report.json'):
            values['layout'] = dict({key:layout[key] for key in ('verdict','controls','counts','scope')}, url=prefix+'layout.json',
                findings=[row for point in layout['checkpoints'] for row in point['checks'] if row['status'] in ('failed','review','error')][:100])
    if report.get('execution_mode') == 'sequential' and report.get('verdict') == 'running':
        role = report.get('collection',{}).get('currentRole')
        values['stageMessage'] = '逐台采集：' + ({'phone':'手机','tablet':'平板','2in1':'电脑'}.get(role,'等待当前批次完成'))
    for role,device in report.get('devices',{}).items():
        try: image=artifact(directory,device.get('final_screenshot'),'.png').relative_to(directory.resolve()).as_posix()
        except (ValueError,OSError): image=None
        values['threeDevices'][role]=dict(target=device.get('target'),verdict=device.get('verdict'),screenshotUrl=prefix+image if image else None)
    values['steps']=[dict(step=p.get('label') or p.get('id'),status='completed' if p.get('checks') else 'pending') for p in report.get('checkpoints',[])]
    return values
