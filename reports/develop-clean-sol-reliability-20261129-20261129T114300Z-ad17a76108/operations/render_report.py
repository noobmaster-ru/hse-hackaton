#!/usr/bin/env python3
"""Render a Russian evidence report from a single frozen measurement and its independent audit."""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re

TASKS = tuple(str(i) for i in range(1,6))
NO = '—'


def read(path, default=None):
    if not path.is_file():
        return default
    with path.open(encoding='utf-8') as stream:
        return json.load(stream)


def short(x):
    return str(x)[:10] if x else NO


def nfmt(x):
    if x is None:
        return NO
    if type(x) is bool:
        return 'да' if x else 'нет'
    if type(x) is int:
        return f'{x:,}'.replace(',',' ')
    if type(x) is float:
        return f'{x:.2f}'.rstrip('0').rstrip('.')
    return str(x)


def table(head, rows):
    def md(v): return nfmt(v).replace('|','\\|').replace('\n',' ')
    return '\n'.join(['| '+' | '.join(head)+' |','| '+' | '.join('---' for _ in head)+' |']+
                     ['| '+' | '.join(md(v) for v in row)+' |' for row in rows])


def delta(start,end):
    if not start or not end:
        return None
    return round((datetime.fromisoformat(end)-datetime.fromisoformat(start)).total_seconds(),3)


def count(d):
    return ', '.join(f'{k} × {v}' for k,v in sorted(d.items())) or NO


def dist(d):
    return ' / '.join(nfmt((d or {}).get(k)) for k in ('p50','max'))


def values(obj, keys):
    return {k:obj[k] for k in keys if k in obj}


def flags(config):
    return {k:values(config.get(k,{}),names) for k,names in {
      'model':('provider','model','temperature','max_tokens','timeout_seconds','retry_limit','request_interval_seconds'),
      'restart':('enabled','max_context_bytes','hard_turns','soft_turns','min_episode_turns','min_remaining_calls','min_remaining_seconds'),
      'target_search':('enabled','max_calls','max_cases_per_task','task_seconds','max_episode_turns','min_general_restarts'),
      'sandbox':('image','wall_timeout_seconds','max_input_bytes','max_stdout_bytes','max_stderr_bytes','pids_limit'),
      'verification':('repetitions',)}.items()}


def ref(marker):
    if not marker: return NO
    out=[]
    for k,name in (('call','req'),('case',''),('candidate',''),('group',''),('replay','replay')):
        if marker.get(k) is not None: out.append((name+' ' if name else '')+str(marker[k]))
    checks=marker.get('checks') or []
    if checks:
        item=checks[-1]
        out.append(f"проверка {item['call']} / {short(item['checker'])}")
    return ', '.join(out) or NO


def candidate_evidence(td, sid, row):
    if not row:
        return None
    cid=row.get('id') or row.get('candidate')
    if not cid or not re.fullmatch(r'candidate-\d+',cid):
        return None
    raw=read(td/'candidates'/f'{cid}.json',{})
    if raw and raw.get('target')!=sid:
        raise ValueError(f'{sid} {cid}: candidate provenance mismatch')
    origin=row.get('call_origin') or raw.get('call_origin') or {}
    record={'candidate':cid,'case':row.get('case',raw.get('case_id')),'sha256':row.get('sha256',raw.get('sha256')),
            'call':origin.get('call_id',row.get('call')),'mode':origin.get('search_mode'),'focus':origin.get('focused_target'),
            'recorded':row.get('recorded'),'audit_outcome':row.get('outcome'),'replay':row.get('replay'),
            'observed':row.get('observed'),'checks':[]}
    for path in sorted((td/'verification'/cid).glob('attempt-*/summary.json')):
        v=read(path)
        record['checks'].append({'attempt':path.parent.name,'call':(v.get('origin') or {}).get('call_id'),
                                'checker':v.get('checker_sha256'),'status':v.get('status'),'reason':v.get('reason')})
    return record


def assemble(root):
    measure=root/'measurement'
    manifest=read(measure/'manifest.json')
    if not manifest: raise ValueError('measurement/manifest.json absent')
    metrics=read(root/'audit/metrics.json',{})
    sessions={str(s['task']):s for s in metrics.get('sessions',[])}
    state=read(measure/'status.json',{}).get('tasks',{})
    rows=[]; tasks={}; configs={}; audit_meta={}
    for t in TASKS:
        launch=manifest.get('sessions',{}).get(t,state.get(t,{}))
        batches=list((measure/'out'/t).glob('*/result.json'))
        if len(batches)>1: raise ValueError(f'task {t}: ambiguous measured sessions')
        batchdir=batches[0].parent if batches else measure/'out'/t/'unstarted'
        batch=read(batchdir/'result.json',{})
        td=batchdir/'tasks'/t
        measured=read(td/'result.json') or batch.get('tasks',{}).get(t,{})
        audit=read(root/'audit'/t/'result.json',{})
        m=sessions.get(t,{})
        if batch and (m.get('session',batch['run_id'])!=batch['run_id'] or audit.get('run_id',batch['run_id'])!=batch['run_id']):
            raise ValueError(f'task {t}: metrics or audit belongs to another session')
        if batch and audit.get('run_result_sha256') and sha256(batches[0].read_bytes()).hexdigest()!=audit['run_result_sha256']:
            raise ValueError(f'task {t}: independent audit bound to another result')
        if m and not batch:
            raise ValueError(f'task {t}: metrics present without measured session')
        cfg=read(batchdir/'config.json',{})
        if cfg:
            if batch.get('config_sha256') and sha256((batchdir/'config.json').read_bytes()).hexdigest()!=batch['config_sha256']:
                raise ValueError(f'task {t}: config hash mismatch')
            configs[t]={'sha256':batch.get('config_sha256'),'budgets':batch.get('budgets'),'effective':flags(cfg)}
        audited=audit.get('tasks',{}).get(t,{}).get('solutions',{})
        audit_meta[t]=values(audit,('status','run_id','run_result_sha256','auditor_sha256','semantics_sha256','replay_image','model_calls'))
        tools=m.get('tools',[]); gens=[g for g in tools if g.get('tool')=='run_generator']
        natural=Counter(c.get('status') for c in m.get('calls',[]))
        focus=Counter(c['focus'] for c in m.get('calls',[]) if c.get('focus') and c.get('kind')=='search')
        phases=m.get('billing',{}).get('by_kind_mode',{})
        groups=m.get('checker_transitions',[])
        counts=m.get('counts',{})
        env=read(td/'build/reference/environment.json',{})
        transitions=[]
        for g in groups:
            group_file=g.get('group','')
            cg=read(td/'verification/groups'/f'{group_file}.json',{}) if re.fullmatch(r'group-\d+',group_file) else {}
            rc=values(g,('group','call','hash','before','after','revision','review','replayed'))
            rc['controls']=len(g.get('controls',[]))
            rc['controls_failed']=sum(c.get('actual')!=c.get('expected') for c in g.get('controls',[]) if 'expected' in c)
            rc['example_count']=cg.get('official_example_count')
            transitions.append(rc)
        orchestration=measured.get('agent',{})
        target_run=orchestration.get('target_search') or {}
        triggers=Counter((e.get('trigger') or {}).get('reason','none') for e in m.get('episodes',[]) if isinstance(e.get('trigger'),dict))
        terminal=Counter(str(e.get('status')) for e in m.get('episodes',[]))
        inventory=read(td/'task.json',{}) or {}
        cpp={f'variant-{i}' for i,sid in enumerate(inventory.get('solutions',[]),1)
             if inventory.get('submissions',{}).get(sid,{}).get('language')=='cpp'}
        excluded_signals=Counter()
        for path in (td/'observations').glob('case-*/comparison.json'):
            obs=read(path)
            for name,v in obs.get('outcomes',{}).items():
                if name in cpp and v.get('signal') and not v.get('failure_type'):
                    excluded_signals[str(v['signal'])]+=1
        task=tasks[t]={'launch':launch.get('state','present' if batch else 'unknown'),
          'finalized':bool(batch.get('finished_at')),'session':batch.get('run_id'),'status':measured.get('status',launch.get('state')),
          'stop':measured.get('stop_reason') or launch.get('reason') or launch.get('stop_reason'),
          'phase_transition':values(target_run,('status','stop_reason','transition','first_target_reply','base_calls','target_calls',
                'base_cases','target_cases','base_seconds','target_seconds','answered_target_episodes')),
          'termination_signals_without_finding':dict(excluded_signals),'episode_triggers':dict(triggers),'episode_statuses':dict(terminal),
          'dial_errors':orchestration.get('provider_failure_counts'),'protocol_errors':orchestration.get('protocol_errors'),
          'config_log':f'measurement/out/{t}/{batchdir.name}/config.json' if cfg else None,
          'audit':audit.get('status'),'coverage':m.get('admissibility'),'pairs':[],
          'elapsed_seconds':measured.get('elapsed_seconds',m.get('elapsed_seconds')),
          'unique':m.get('observed_unique_inputs'),'reference_failures':m.get('reference_failures'),
          'reference_examples':m.get('reference_failure_examples'),'largest_valid':m.get('largest_valid_input'),
          'only_invalid_calls':m.get('only_invalid_new_inputs_search_calls'),'only_duplicate_calls':m.get('only_duplicate_search_calls'),
          'only_failed_reference_calls':m.get('only_failed_references_search_calls'),'billing':m.get('billing'),
          'phases':phases,'physical_status':natural,'focus_search_calls':focus,'episodes':len(m['episodes']) if 'episodes' in m else None,
          'remaining_calls':m.get('local_unspent_physical_calls'),'context_recoveries':m.get('context_recoveries'),
          'checker_counts':values(counts,('checker_creations','checker_revision_attempts','checker_finals_retained',
              'checker_finals_reopened','checker_final_reviews','verification_groups','verification_pairs')),
          'checker_transitions':transitions,'generators':{'calls':len(gens),'executed_successfully':sum(g.get('helper_executed_successfully',False) for g in gens),
             'distinct_hashes':len({g['source_sha256'] for g in gens if g.get('source_sha256')}),
             'syntax':dict(Counter(g.get('syntax','unknown') for g in gens if g.get('helper_executed_successfully'))),
             'examples':[values(g,('call','focus','source_sha256','status','tested','duplicates','reference_issues','syntax')) for g in
                      sorted((g for g in gens if g.get('helper_executed_successfully')),key=lambda g:-(g.get('tested') or 0))[:2]],
             'ref_failure_followups':[values(g,('call','status','next_search_call','next_search_new_cases')) for g in tools if g.get('next_search_call')][:3]},
          'toolchain':env.get('toolchain'),'resource_limits':(read(td/'task.json',{}) or {}).get('limits')}
        for i in range(1,6):
            sid=f'{t}-{i}'
            pair=m.get('pairs',{}).get(sid,{})
            solution=measured.get('solutions',{}).get(sid,{})
            ar=audited.get(sid,{})
            full=audit.get('status')=='completed' and sid in audited
            candidates=ar.get('candidates',[])
            selected_id=solution.get('candidate_id') if solution.get('status')=='verified' else None
            sel=next((r for r in candidates if r.get('selected')),None)
            if ar and ar.get('selected')!=selected_id:
                raise ValueError(f'{sid}: independent and selected candidate IDs disagree')
            selected=candidate_evidence(td,sid,sel or ({'id':selected_id} if selected_id else None))
            accepted=next((r for r in candidates if r.get('outcome')=='confirmed'),None)
            accepted_marker=candidate_evidence(td,sid,accepted)
            raw_example=next(iter(pair.get('raw_candidate_examples',[])),None)
            first=candidate_evidence(td,sid,raw_example)
            selection_status=(sel or {}).get('outcome')
            if selected_id is None: selection='absent'
            elif ar.get('confirmed_selected'): selection='confirmed'
            elif selection_status in ('invalid_input','match'): selection='refuted'
            elif selection_status=='confirmed': selection='different_class'
            elif selection_status=='did_not_repeat': selection='did_not_repeat'
            elif selection_status: selection=selection_status
            else: selection='unassessed'
            outcomes=dict(Counter(r.get('outcome','pending') for r in candidates))
            item={'pair':sid,'task':t,'launch':task['launch'],'local':solution.get('status',task['launch']),
                  'stop':solution.get('stop_reason') or task['stop'],'selected_state':selection,'selected':selected,
                  'independent_selected':ar.get('confirmed_selected') if full or ar.get('confirmed_selected') else None,
                  'independent_corpus':ar.get('confirmed_corpus') if full or ar.get('confirmed_corpus') else None,
                  'recovered':bool(accepted and not accepted.get('selected') and not ar.get('confirmed_selected')),
                  'audit_finished':full,'oracle':accepted_marker,'audited_outcomes':outcomes,'raw':pair.get('candidate_count',solution.get('raw_candidates')),
                  'first_raw':first,'executed':pair.get('executed_pairs',solution.get('observations')),'valid_executed':pair.get('valid_executed_pairs'),
                  'execution_outcomes':pair.get('execution_outcomes'),'verifications':pair.get('verifications'),
                  'outcome_example':pair.get('outcome_example'),'cpu_max_seconds':pair.get('max_cpu_seconds'),
                  'ram_max_bytes':pair.get('max_peak_memory_bytes'),'search_cpu_seconds':pair.get('search_cpu_seconds'),
                  'oom':pair.get('oom_observations'),'verification_examples':pair.get('verification_example')}
            if m.get('admissibility') is not None and item['executed'] is not None and item['valid_executed'] is None:
                item['valid_executed']=0
            rows.append(item)
            task['pairs'].append(sid)
    compact={'manifest':values(manifest,('run_id','started_at','finished_at','status','stop_reason','code_sha','image',
              'dataset_sha256','profile_sha256','override_sha256','max_parallel','order','cpu_count','cgroup_controllers')),
             'collector_duration_seconds':delta(manifest.get('started_at'),manifest.get('finished_at')),
             'active_session_wall_seconds':metrics.get('wall_seconds'),'billing':metrics.get('billing',{}),
             'metrics_input_auditor_sha256':metrics.get('input_auditor_sha256'),'tasks':tasks,'audit':audit_meta,'configs':configs,'pairs':rows}
    compact['totals']={k:sum(pred(r) for r in rows) for k,pred in {
         'planned':lambda r:True,'local_verified':lambda r:r['local']=='verified',
         'independent_selected':lambda r:r['independent_selected'] is True,'oracle':lambda r:r['independent_corpus'] is True,
         'definitely_refuted':lambda r:r['selected_state']=='refuted','different_class':lambda r:r['selected_state']=='different_class',
         'not_repeated':lambda r:r['selected_state']=='did_not_repeat','recovered_from_unselected':lambda r:r['recovered'],
         'audit_complete_pairs':lambda r:r['audit_finished'],'executed_pairs':lambda r:(r['executed'] or 0)>0,
         'pairs_with_raw':lambda r:(r['raw'] or 0)>0}.items()}
    return compact

def diagnosis(row):
    if row['launch'] in ('unstarted','queued'): return 'сессия не стартовала'
    if row['local']=='error' or row['stop']=='compilation_error': return row['stop'] or 'техническая ошибка'
    if row['selected_state']=='refuted':
        return 'выбранный вход недопустим' if row['selected']['audit_outcome']=='invalid_input' else 'судья принял ответ варианта'
    if row['independent_selected']: return 'выбранный финал воспроизведён'
    if row['recovered']: return 'свидетель найден среди других кандидатов'
    if row['selected_state'] in ('different_class','did_not_repeat'):return 'другой класс при replay' if row['selected_state']=='different_class' else 'класс не воспроизведён'
    if row['audit_finished'] and row['raw'] and row['audited_outcomes'].get('invalid_input')==row['raw']:return 'все сырые кандидаты недопустимы'
    if row['audit_finished'] and row['audited_outcomes']:return count(row['audited_outcomes'])
    if row['raw']==0 and row['executed']:return 'вариант исполнен, кандидатов нет'
    if row['raw'] and not row['audit_finished']:return 'независимая оценка неполна'
    if row['executed']==0:return 'нет исполнения варианта'
    return 'состояние не установлено'


def anchors(r):
    def marker(x):
        return ref(x) if x else None
    result=[]
    for title,k in (('финал','selected'),('oracle','oracle'),('первый','first_raw')):
        obj=r.get(k)
        if not obj or any(x[0]==obj.get('candidate') for x in result):continue
        result.append((obj.get('candidate'),title+' '+marker(obj)))
    if not result:
        obs=next(iter((r.get('outcome_example') or {}).values()),None)
        if obs:return ref(obs)
    return ' · '.join(x[1] for x in result[:2]) or NO


def headline(d):
    z=d['totals']
    return (f"Локально закрыто **{z['local_verified']}/25**, независимый replay подтвердил **{z['independent_selected']}/25** "
            f"выбранных финалов. По всем сохранённым кандидатам подтверждено **{z['oracle']}/25** пар. "
            f"Завершён независимый разбор {z['audit_complete_pairs']} пар из 25.")


def comparison(d):
    z=d['totals']
    return table(['Прогон','Локальные финалы','Принятые выбранные финалы','Oracle по корпусу','Прочие кандидаты, восстановившие пару'],[
        ['Первый очный',None,7,10,3],['Прежний high-quota, C++17',11,3,11,8],
        ['Текущий',z['local_verified'],z['independent_selected'],z['oracle'],z['recovered_from_unselected']]])


def traces(d):
    result=[]
    pairs=sorted(d['pairs'],key=lambda r:(not r['recovered'],r['selected_state']!='refuted',not r['independent_selected']))
    for r in pairs:
        item=r.get('oracle') or r.get('selected')
        if item:
            obs=item.get('observed') or []
            result.append(f"**Вариант {r['pair']}.** {diagnosis(r).capitalize()}. "
                          f"{ref(item)}. Исход независимого разбора — {nfmt(item.get('audit_outcome'))}. "
                          f"Классы свежих исполнений — {', '.join(obs) or NO}.")
            break
    for t,s in d['tasks'].items():
        g=next((x for x in s['checker_transitions'] if x.get('replayed') or x.get('review')),None)
        if g:
            result.append(f"**Ревизия в задаче {t}.** В запросе {g['call']} группа {g['group']} сохранила "
                          f"{g['controls']} контролей. Хеш до и после — {short(g.get('before'))} / {short(g.get('after'))}. "
                          f"Исходы повторной проверки финалов — {count(Counter((g.get('replayed') or {}).values()))}.")
            break
    for t in ('5','3','2','1','4'):
        s=d['tasks'][t]
        next_search=next(iter(s['generators']['ref_failure_followups']),None)
        if next_search:
            result.append(f"**Отказ эталона в задаче {t}.** Запрос {next_search['call']} привёл к отказу эталона на всех новых входах инструмента. "
                          f"Следующее поисковое действие — запрос {next_search['next_search_call']}. "
                          f"По происхождению его новых входов зарегистрированы {count(next_search['next_search_new_cases'])}.")
            break
    for t in TASKS:
        if len(result)>=3:break
        s=d['tasks'][t]
        examples=s['generators']['examples']
        if examples:
            g=examples[0]
            result.append(f"**Генератор задачи {t}.** Запрос {g['call']}, source SHA {short(g.get('source_sha256'))}. "
                          f"Новых входов — {nfmt(g.get('tested'))}, повторных — {nfmt(g.get('duplicates'))}, отказов эталона — {nfmt(g.get('reference_issues'))}.")
    if not result:
        result.append("В распакованном журнале пока нет проверяемой цепочки запроса, инструмента и исполнения.")
    return result[:3]


def report(d, related):
    ts=d['tasks']; rows=d['pairs']; z=d['totals']; manifest=d['manifest']; b=d['billing']
    render=['# Надёжность поиска контрпримеров','',headline(d),'',
            f"Независимый судья опроверг {z['definitely_refuted']} выбранных финалов из-за недопустимого входа или корректного ответа варианта. "
            f"Отдельно зарегистрированы расхождения по классу — {z['different_class']}, "
            f"невоспроизведённые финалы — {z['not_repeated']}. Платформенное судейство в журнале отсутствует.",'',
            comparison(d),'',
            'Исторические значения относятся к самостоятельным прогонам. Текущий эксперимент меняет среду, политику поиска и бюджеты одновременно, поэтому разница HSR не оценивает отдельное изменение.','',
            '## Что было запущено','',
            f"Run ID `{manifest.get('run_id',NO)}`. Код `{manifest.get('code_sha',NO)}`. Образ `{manifest.get('image',NO)}`. "
            f"SHA256 исходного датасета `{manifest.get('dataset_sha256',NO)}`. Одновременно разрешено до {nfmt(manifest.get('max_parallel'))} задач.",'',
            f"Статус контроллера `{manifest.get('status',NO)}`, причина `{manifest.get('stop_reason') or 'не указана'}`. "
            f"С {nfmt(manifest.get('started_at'))} до {nfmt(manifest.get('finished_at'))}, {nfmt(d['collector_duration_seconds'])} с по манифесту. "
            f"Интервал пяти сессий по пакетному журналу — {nfmt(d['active_session_wall_seconds'])} с.",'']
    configs=d['configs']
    if configs:
        cfg=next(iter(configs.values()))
        model=cfg['effective']['model']; target=cfg['effective']['target_search']; budgets=cfg['budgets'] or {}
        render+=[f"Модель `{model.get('model',NO)}`, маршрут `{model.get('provider',NO)}`, лимит вывода {nfmt(model.get('max_tokens'))} токенов, "
                  f"таймаут запроса {nfmt(model.get('timeout_seconds'))} с. В первой стартовавшей сессии по порядку номеров базовый и адресный бюджеты "
                  f"{nfmt(budgets.get('max_calls'))} + {nfmt(budgets.get('target_max_calls'))} физических запросов, "
                  f"{nfmt(budgets.get('max_cases_per_task'))} + {nfmt(target.get('max_cases_per_task'))} уникальных входов, "
                  f"{nfmt(budgets.get('task_seconds'))} + {nfmt(target.get('task_seconds'))} секунд.",'']
    toolchains={json.dumps(s.get('toolchain'),sort_keys=True,ensure_ascii=False) for s in ts.values() if s.get('toolchain')}
    if toolchains:
        render+=['Версии программ внутри образа — '+', '.join(f"`{entry}`" for entry in sorted(toolchains))+'.','']
    render += [table(['Задача','Запуск','Стоп','Аудит','Вызовы','Общий / адресный search','Summary','Reserve¹','Время, с'],
       [[t,s['launch'],s['stop'],s['audit'],(s['billing'] or {}).get('physical_calls'),
         ' / '.join(str(s['phases'].get('search/'+k,0)) for k in ('general','target')) if s['billing'] else None,
         sum(v for k,v in s['phases'].items() if k.startswith('episode_summary/')) if s['billing'] else None,
         s['remaining_calls'],s['elapsed_seconds']] for t,s in ts.items()]),'',
       '¹ Остаток до полного физического лимита сессии. Пропуски обозначены тире. Незавершённый аудит даёт нижнюю границу числа подтверждений.','',
       table(['Задача','Переход к адресной фазе','После вызовов / входов','Адресные эпизоды с ответом','Сигналы смены эпизода','Фокус → поисковых вызовов'],
       [[t,v.get('phase_transition',{}).get('transition',{}).get('reason') if isinstance(v.get('phase_transition',{}).get('transition'),dict) else v.get('phase_transition',{}).get('status'),
         ' / '.join(nfmt((v['phase_transition'].get('transition') or {}).get(k)) for k in ('calls','cases')),
         v['phase_transition'].get('answered_target_episodes'),count(v['episode_triggers']),count(v['focus_search_calls'])] for t,v in ts.items()]),'',
       '## Расход и исполнение','',
       table(['Физических запросов','Входных токенов','Выходных токенов','Известно токенов','Без total_tokens','Известно USD','Без цены'],
       [[b.get(k) for k in ('physical_calls','prompt_tokens_observed','completion_tokens_observed','total_tokens_observed','total_tokens_missing_calls','cost_usd_observed','cost_usd_missing_calls')]]),'',
       f"Размер запроса, p50 / max, байт — {dist(b.get('request_bytes'))}. Вход контекста, p50 / max, токенов — {dist(b.get('prompt_tokens'))}. "
       f"HTTP 413 — {(b.get('http') or {}).get('413',0) if b else NO}, повторы транспорта — {nfmt(b.get('retry_calls'))}. "
       "Стоимость суммируется из response.usage.cost. Расход вызовов без usage остаётся неизвестным.",'']
    dur=d['collector_duration_seconds']
    if dur and b.get('physical_calls') is not None:
        unique=sum(s['unique'] or 0 for s in ts.values())
        render += [f"Совокупная пропускная способность за интервал контроллера — {60*b['physical_calls']/dur:.2f} физических запросов/мин и "
                   f"{60*unique/dur:.2f} сохранённых уникальных входов/мин.",'']
    render += [table(['Задача','Новых входов','Допустим / недопустим / неизвестен','Отказы эталона','Запусков вариантов','Только повторы / недопустимые / отказы¹','Генераторы успешные / всего','Context recoveries'],
      [[t,s['unique'],' / '.join(str(s['coverage'].get(k,0)) for k in ('valid','invalid','unsupported')) if s['coverage'] is not None else None,
        count(s['reference_failures'] or {}),sum(r['executed'] or 0 for r in rows if r['task']==t) if s['unique'] is not None else None,
        ' / '.join(nfmt(len(s[k]) if s[k] is not None else None) for k in ('only_duplicate_calls','only_invalid_calls','only_failed_reference_calls')),
        f"{s['generators']['executed_successfully']} / {s['generators']['calls']}" if s['billing'] else None,
        s['context_recoveries']] for t,s in ts.items()]),'',
      '¹ Количества физических поисковых запросов, в которых все действия или все новые входы относятся к указанной категории. Категории могут пересекаться.','',
      'Число исключённых исходов с сигналом процесса C++ без зарегистрированного алгоритмического класса — '
      +str(sum(sum(s['termination_signals_without_finding'].values()) for s in ts.values()))+'. '
      'Такие события не добавляют подтверждений. Счётчики сигналов по задачам доступны в summary.json.','',
      '## Проверка кандидатов','',
      table(['Задача','Версии созданы','Попытки ревизии','Запросы финальной ревизии','Финалы сохранены / открыты','Исходы групп'],
      [[t,s['checker_counts'].get('checker_creations',0) if s['billing'] else None,
        s['checker_counts'].get('checker_revision_attempts',0) if s['billing'] else None,
        s['checker_counts'].get('checker_final_reviews',0) if s['billing'] else None,
        ' / '.join(str(s['checker_counts'].get(k,0)) for k in ('checker_finals_retained','checker_finals_reopened')) if s['billing'] else None,
        count(Counter(g.get('revision') or 'зарегистрирован' for g in s['checker_transitions']))] for t,s in ts.items()]),'',
      '## Карта 25 вариантов','',
      table(['Пара','Цель','Вариант исполнен / допустимых','Кандидаты','Выбранный финал','Oracle','Наблюдаемый результат','Пример в журнале'],
      [[r['pair'],r['local'],f"{nfmt(r['executed'])} / {nfmt(r['valid_executed'])}",r['raw'],r['selected_state'],r['independent_corpus'],
       diagnosis(r),anchors(r)] for r in rows]),'',
      'Пути попыток проверки, SHA256 входов и исходы свежих повторений доступны для выбранного и первого подтверждённого свидетеля в JSON. '
      'Для вариантов без кандидата сообщение о совпадениях относится к выполненным входам. Причина отсутствия гипотезы по этим счётчикам неизвестна. [Данные отчёта](summary.json)','',
      '## Пятая задача','']
    s=ts['5']; gs=s['generators']; scale=s['largest_valid'] or {}
    if s['unique'] is None:
        render += [f"Состояние сессии — {nfmt(s['launch'])}, причина — {nfmt(s['stop'])}. Наблюдения о поисковом поведении отсутствуют.",'']
    else:
        render += [f"Сессия сгенерировала {s['unique']} уникальных входов. Наибольший вход, принятый независимым парсером, — "
                   f"{nfmt(scale.get('bytes'))} байт ({ref(scale)}). На адресные цели приходятся {count(s['focus_search_calls'])} поисковых запросов. "
                   f"Из {gs['calls']} вызовов генератора helper исполнился успешно {gs['executed_successfully']} раз, "
                   f"в журнале {gs['distinct_hashes']} различных хешей генераторов.",'']
        if gs['examples']:
            render += [table(['Запрос','Фокус','SHA кода','Новых','Повторов','Отказов эталона','Синтаксис'],
                          [[g.get('call'),g.get('focus'),short(g.get('source_sha256')),g.get('tested'),g.get('duplicates'),g.get('reference_issues'),g.get('syntax')] for g in gs['examples']]),'']
        render += ['Категория синтаксиса фиксирует наличие цикла, сортировки или экстремума. Полезность критерия отбора и количество проверенных внутренних параметров требуют отдельного измерения.','']
    render+=['## Трассировки','',*['- '+x for x in traces(d)],'']
    if related:
        render+=['## Дополнительные материалы','',*['- ['+label+']('+p+')' for label,p in related],'']
    return '\n'.join(render)+'\n'


def defense(d):
    z=d['totals']; b=d['billing']; ts=d['tasks']
    checked=sum(s['checker_counts'].get('checker_revision_attempts',0) for s in ts.values())
    context=sum(s['context_recoveries'] or 0 for s in ts.values())
    s5=ts['5']; m=d['manifest']
    bullets=[headline(d),
             f"Число пар с исполнением варианта — {z['executed_pairs']}; с сырым кандидатом — {z['pairs_with_raw']}. "
             f"Сохранённый альтернативный вход восстановил {z['recovered_from_unselected']} пар.",
             f"В обработанном журнале зафиксировано {checked} попыток ревизии checker. "
             f"Независимый судья опроверг {z['definitely_refuted']} выбранных финалов. "
             "Переигрывание старого финала и новый поиск имеют разные следы в журнале.",
             f"Наблюдаемый вход модели — {dist(b.get('prompt_tokens'))} токенов p50/max. "
             f"Зарегистрировано {context} восстановлений контекста. Физических запросов — {nfmt(b.get('physical_calls'))}.",
             f"В пятой задаче статус {nfmt(s5['status'])}, уникальных входов {nfmt(s5['unique'])}, "
             f"наибольший независимо допустимый — {nfmt((s5['largest_valid'] or {}).get('bytes'))} байт.",
             "Оценка внешним судейством платформы не проводилась. Изменение показателей в одном стохастическом запуске "
             "с обновлёнными лимитами и средой не позволяет оценить отдельный причинный эффект."]
    return '\n'.join(['# Данные для защиты','',f"Эксперимент `{m.get('run_id',NO)}`, код `{m.get('code_sha',NO)}`.",'',
                      *[f'{i}. {text}' for i,text in enumerate(bullets,1)],'',comparison(d),'',
                      '## Следы конкретных решений','',*['- '+v for v in traces(d)],'',
                      'Полная таблица всех пар и методика подсчёта приведены в основном отчёте. [Отчёт](README.md) · [Данные](summary.json)',''])+'\n'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log_root',type=Path,help='Directory containing measurement/ and audit/')
    parser.add_argument('--out',required=True,type=Path,help='Destination for README.md, defense-notes.md, summary.json')
    parser.add_argument('--related',action='append',default=[],metavar='LABEL=RELATIVE_PATH',
                        help='Link a file already in the output directory or expected report tree')
    args=parser.parse_args()
    data=assemble(args.log_root)
    related=[]
    for entry in args.related:
        label,sep,path=entry.partition('=')
        if not sep or not label or not path or Path(path).is_absolute() or '..' in Path(path).parts or not (args.out/path).is_file():
            parser.error('--related requires label and existing file path below --out')
        related.append((label,path))
    args.out.mkdir(parents=True,exist_ok=True)
    for name,body in (('README.md',report(data,related)),('defense-notes.md',defense(data)),
                      ('summary.json',json.dumps(data,indent=2,ensure_ascii=False)+'\n')):
        dst=args.out/name
        tmp=dst.with_suffix(dst.suffix+'.tmp')
        tmp.write_text(body,encoding='utf-8')
        tmp.replace(dst)
    print(json.dumps(data['totals'],ensure_ascii=False))

if __name__=='__main__':
    main()
