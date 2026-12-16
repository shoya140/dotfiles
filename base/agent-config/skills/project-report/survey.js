export const meta = {
  name: 'project-report-survey',
  description: 'プロジェクトの課題、Issue と PR、宙に浮いている作業を担当ごとに調べ、別の担当が検証する',
  phases: [{ title: '調査' }, { title: '検証' }],
}

const { run, skill, root, areas, perVerifier = 4 } = args
const guide = `${skill}/agent-guide.md`
const tool = `python3 ${skill}/report.py`
const result = {
  type: 'object',
  properties: {
    passed: { type: 'boolean', description: 'report.py check が OK を出したか' },
    summary: { type: 'string', description: '分かったことの要約。3 文まで' },
  },
  required: ['passed', 'summary'],
}

const survey = async area => {
  const flags = [
    area.covers?.length ? `--covers ${area.covers.join(',')}` : '',
    area.previous?.length ? `--previous ${area.previous.join(',')}` : '',
  ].join(' ')
  const done = await agent(
    [
      `プロジェクトの状況の調査で、「${area.title}」を担当する。`,
      `はじめに ${guide} を読み、共通の決まりと、担当する種類の節に従う。`,
      `見る範囲: ${area.scope}`,
      `run: ${run}`,
      `元のリポジトリ (履歴を見るときだけ使う): ${root}`,
      `一時フォルダ: ${run}/tmp/${area.key}`,
      area.covers?.length ? `全件を判定する一覧: ${area.covers.join('、')}` : '',
      area.previous?.length ? `答える前回の項目: ${area.previous.join('、')}` : '',
      `結果は ${run}/out/${area.key}.json に書き、次のコマンドが OK を出すまで直す: ${tool} check ${run}/out/${area.key}.json ${flags}`,
    ]
      .filter(Boolean)
      .join('\n'),
    { label: area.key, phase: '調査', schema: result },
  )
  if (!done?.passed) log(`${area.key} の調査が終わっていない`)
  return { key: area.key, passed: !!done?.passed, summary: done?.summary ?? '途中で止まった' }
}

const verify = async (done, n) => {
  const keys = done.filter(d => d.passed).map(d => d.key)
  if (!keys.length) return null
  const file = `${run}/verify/${keys[0]}.json`
  const checked = await agent(
    [
      'プロジェクトの状況の調査で、検証を担当する。',
      `はじめに ${guide} を読み、共通の決まりと「検証の担当」の節に従う。`,
      `検証するもの: ${keys.map(k => `${run}/out/${k}.json`).join('、')}`,
      `一時フォルダ: ${run}/tmp/verify-${keys[0]}`,
      `run: ${run}`,
      `元のリポジトリ (履歴を見るときだけ使う): ${root}`,
      `結果は ${file} に書き、次のコマンドが OK を出すまで直す: ${tool} check ${file} --covers ${keys.join(',')}`,
    ].join('\n'),
    { label: `検証 ${n + 1}`, phase: '検証', schema: result },
  )
  if (!checked?.passed) log(`${keys.join('、')} の検証が終わっていない`)
  return { keys, passed: !!checked?.passed, summary: checked?.summary ?? '途中で止まった' }
}

const groups = []
for (let i = 0; i < areas.length; i += perVerifier) groups.push(areas.slice(i, i + perVerifier))

const results = await parallel(
  groups.map((group, n) => async () => {
    const done = await parallel(group.map(area => () => survey(area)))
    const surveyed = done.map((d, i) => d ?? { key: group[i].key, passed: false, summary: '途中で止まった' })
    return { surveyed, verified: await verify(surveyed, n) }
  }),
)

return {
  surveyed: results.filter(Boolean).flatMap(r => r.surveyed),
  verified: results.filter(Boolean).map(r => r.verified).filter(Boolean),
}
