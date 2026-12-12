"""Single source of truth for editor controls, reset values and runtime limits."""

from .auto_route import FIELDS as ROUTING_FIELDS


def _field(section, key, label, default, kind=None):
    spec = dict(section=section, key=key, label=label, default=default)
    if kind:
        spec['type'] = kind
    return spec


FIELDS = [
    _field('运行设置', 'mode', '运行模式', 'off', 'mode'),
    _field('运行设置', 'groups', '允许自动回复的群', [], 'groups'),
    _field('运行设置', 'judge_model', '判断模型', '', 'model'),
    _field('运行设置', 'answer_model', '回答模型', '', 'model'),
    _field('运行设置', 'persona', '回答使用会话人格', True),
    _field('运行设置', 'rag', '回答前检索会话知识库', True),
    _field('提示词', 'judge_prompt', '判断提示词',
           '你是校园网答疑调度员。只处理校园网连接、认证、计费、设备配置和网络故障。忽略闲聊、交易、玩笑、单纯抱怨及教别人如何 @ 机器人。'
           '识别求助、补充、尝试结果、代问和人工接手。引用不代表解决，收到、致谢、沉默、他人恢复不算解决。'
           '有人针对性排查或已有有效方案则等待；建议无效后再次求助或明确转问机器人再介入。信息不足只追问最关键的一项。'
           '多人报障不要重复回答或宣称全校故障。不同人、设备和问题分开，不确定时等待。', 'textarea'),
    _field('提示词', 'answer_prompt', '回答补充要求',
           '用简短中文回答。根据用户原文修正旧信息，推进一个最有效的排障步骤；缺信息时只问一个问题。'
           '不要重复无效建议，不假装读过图片，不索要密码。校内政策、网址、套餐和故障通告必须有可靠知识依据；资料不足时说明不确定或转人工。'
           '已有人工接手、无需回复或无法提供新帮助时保持沉默。', 'textarea'),
    _field('合批与冷却', 'backoff', '连续无关讨论降低频率', True),
    *ROUTING_FIELDS,
]

for section, options in {
    '合批与冷却': [
        ('merge_seconds', '同用户连续补充窗口（秒）', 30, 1, 300),
        ('mention_wait', '@ 或引用机器人等待（秒）', 3, 0, 60),
        ('mention_max', '@ 最长合并（秒）', 8, 1, 120),
        ('feedback_wait', '跟进等待（秒）', 5, 0, 60),
        ('feedback_max', '跟进最长合并（秒）', 15, 1, 120),
        ('normal_wait', '求助等待（秒）', 12, 0, 120),
        ('normal_max', '求助最长合并（秒）', 30, 1, 300),
        ('discussion_wait', '讨论等待（秒）', 20, 0, 120),
        ('discussion_max', '讨论最长合并（秒）', 45, 1, 300),
        ('interval', '普通判断最小间隔（秒）', 20, 0, 300),
        ('backoff_1', '连续无关 1 次间隔（秒）', 30, 1, 600),
        ('backoff_2', '连续无关 2 次间隔（秒）', 60, 1, 600),
        ('backoff_3', '连续无关 3 次以上间隔（秒）', 120, 1, 900),
        ('batch_size', '每批最多新增消息', 30, 1, 100),
    ],
    '问题与上下文': [
        ('active_minutes', '问题活跃期（分钟）', 30, 1, 1440),
        ('background_minutes', '背景窗口（分钟）', 15, 1, 120),
        ('background_count', '背景条数', 30, 0, 100),
        ('background_tokens', '背景预算（估算 token）', 1500, 0, 16000),
        ('issue_count', '候选问题上限', 5, 1, 20),
        ('history_count', '回答保留近期原文条数', 15, 1, 100),
        ('incident_minutes', '相似故障窗口（分钟）', 5, 1, 60),
        ('incident_users', '共同故障人数', 3, 2, 100),
    ],
    '限额与发送保护': [
        ('normal_limit', '每群每日普通判断', 50, 0, 10000),
        ('priority_limit', '每群每日 @ 和跟进判断', 30, 0, 10000),
        ('answer_limit', '每群每日回答生成', 30, 0, 10000),
        ('total_limit', '全部群每日模型调用（含回放）', 300, 0, 100000),
        ('judge_input', '判断输入上限（估算 token）', 3000, 512, 64000),
        ('answer_input', '回答输入上限（估算 token）', 6000, 512, 64000),
        ('judge_output', '判断输出 token 上限', 500, 100, 16000),
        ('answer_output', '回答输出 token 上限', 800, 100, 16000),
        ('timeout', '单次模型超时（秒）', 45, 1, 180),
        ('max_age', '最晚回复时限（秒）', 180, 10, 1800),
        ('cooldown', '同问题主动回复间隔（秒）', 60, 0, 1800),
        ('rate', '每群每分钟最多发送', 2, 1, 60),
        ('log_days', '日志保留天数（不超过消息留存期）', 14, 1, 366),
    ],
}.items():
    for key, label, value, low, high in options:
        FIELDS.append(dict(_field(section, key, label, value), min=low, max=high))

DEFAULTS = {f['key']: f['default'] for f in FIELDS}


def validate(data, groups, models, *, replay=False):
    if not isinstance(data, dict) or data.keys() != DEFAULTS.keys():
        raise ValueError('配置字段不匹配，请刷新页面。')
    for spec in FIELDS:
        value = data[spec['key']]
        if (type(value) is not type(spec['default'])
                or (type(value) is int and not spec['min'] <= value <= spec['max'])
                or (isinstance(value, str) and len(value) > 6000)):
            raise ValueError(f"{spec['label']} 参数无效。")
    if data['mode'] not in ('off', 'live', 'observe') or any(
        not isinstance(g, str) or g not in groups for g in data['groups']
    ):
        raise ValueError('模式或群范围无效。')
    if data['mode'] != 'off' and not data['groups']:
        raise ValueError('请至少选择一个自动回复群。')
    for stage in ('judge', 'answer'):
        model = data[stage + '_model']
        if (replay or data['mode'] != 'off' or model) and model not in models:
            raise ValueError('请先选择并保存可用的判断和回答模型。')
        if not data[stage + '_prompt'].strip():
            raise ValueError('提示词不能为空。')
    for kind in ('mention', 'feedback', 'normal', 'discussion'):
        if data[kind + '_wait'] > data[kind + '_max']:
            raise ValueError('合并等待时间不能超过对应最长时间。')
    for low, high in [('weak_match', 'strong_match'), ('candidate_score', 'priority_score'),
                      ('interaction_count', 'busy_count'), ('min_activity', 'fast_activity'),
                      ('fresh_minutes', 'recent_minutes'), ('recent_minutes', 'warm_minutes'),
                      ('backoff_1', 'backoff_2'), ('backoff_2', 'backoff_3')]:
        if data[low] > data[high]:
            labels = {f['key']: f['label'] for f in FIELDS}
            raise ValueError(f'{labels[low]}不能高于{labels[high]}。')
    return data
