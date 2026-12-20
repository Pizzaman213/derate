// What the chat composer's thinking control offers and sends, per model. A
// wrong family row sends a switch the template never reads; a wrong options
// shape is a 400 from vLLM or, sent to a provider, a refusal for an unknown
// field. Both are invisible to types: every value here is a valid string.
import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './reasoning.ts')
const { check, done } = report()

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b)

{
  const p = M.profileFor('Qwen/Qwen3-8B')
  check(p.kind === 'toggle' && p.key === 'enable_thinking' && p.defaultOn === true && p.parser === 'qwen3', 'Qwen3-8B: enable_thinking switch, default on, parser qwen3')
}
{
  const p = M.profileFor('Qwen/Qwen4-27B')
  check(p.kind === 'toggle' && p.key === 'enable_thinking' && p.defaultOn && p.parser === 'qwen4', 'Qwen4 has its own default-on thinking family and parser')
}
check(M.profileFor('Qwen/Qwen3-235B-A22B-Thinking-2507').kind === 'always', 'Qwen3 Thinking-2507 always thinks (no switch)')
check(M.profileFor('Qwen/Qwen3-30B-A3B-Instruct-2507').kind === 'none', 'Qwen3 Instruct-2507 never thinks')
for (const id of ['Qwen/Qwen3-Coder-30B-A3B-Instruct', 'Qwen/Qwen3-Next-80B-A3B-Instruct']) {
  check(M.profileFor(id).kind === 'none', `${id} is explicitly non-thinking`)
}
check(M.profileFor('Qwen/Qwen3-Next-80B-A3B-Thinking').kind === 'always', 'Next Thinking retains its reasoning profile')
check(M.profileFor('qwen4-finetunes/Llama-3.1-8B').kind === 'none' && M.profileFor('qwen3-tools/Llama-3.1-8B').kind === 'none', 'publisher names cannot invent a checkpoint family')
check(M.profileFor('openai/gpt-oss-20b').kind === 'effort', 'gpt-oss is an effort ladder')
check(M.profileFor('Qwen/Qwen2.5-0.5B-Instruct').kind === 'none', 'Qwen2.5 has no known switch')
check(M.profileFor('deepseek-ai/DeepSeek-V3.1').key === 'thinking', 'DeepSeek-V3.1 reads the `thinking` key')
check(M.profileFor('o3-mini').kind === 'effort' && M.profileFor('openai/o4-mini').kind === 'effort', 'OpenAI o-series is an effort ladder')
for (const [id, kind, parser, tools] of [
  ['thinkingmachines/Inkling-2-Mini', 'effort', 'inkling', 'inkling'],
  ['zai-org/GLM-5.3-Flash', 'always', 'glm47', 'glm47'],
  ['zai-org/GLM-5.1', 'toggle', 'glm47', 'glm47'],
  ['nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-BF16', 'toggle', 'nemotron_v3', 'qwen3_coder'],
  ['openbmb/MiniCPM5-2B', 'toggle', 'qwen3', 'minicpm5'],
  ['MiniMaxAI/MiniMax-M2.5', 'always', 'minimax_m2', 'minimax_m2'],
  ['deepseek-ai/DeepSeek-V4-Flash', 'toggle', 'deepseek_v4', 'deepseek_v4'],
  ['allenai/Olmo-3-32B-Think', 'always', 'olmo3', 'olmo3'],
  ['allenai/Olmo-3-7B-Instruct', 'none', null, 'olmo3'],
  ['Qwen/Qwen3.8-27B', 'toggle', 'qwen3', 'qwen3_coder'],
  ['Qwen/Qwen3-Coder-30B-A3B-Instruct', 'none', null, 'qwen3_coder'],
  ['Qwen/Qwen2.5-7B-Instruct', 'none', null, 'hermes'],
  ['openai/gpt-oss-20b', 'effort', 'openai_gptoss', 'openai'],
  ['inkling-fans/Llama-3.1-8B', 'none', null, null],
]) {
  const p = M.profileFor(id)
  check(p.kind === kind && p.parser === parser && M.toolParserFor(id) === tools, `${id}: ${kind}, thinking ${parser}, tools ${tools}`)
}
for (const id of ['deepseek-ai/DeepSeek-R1-0528-Qwen3-8B', 'Qwen/Qwen3-Embedding-0.6B', 'meta-llama/Llama-3.1-8B-Instruct']) {
  check(M.toolParserFor(id) === null, `${id}: no tool-call parser is guessed`)
}
check(M.profileFor('olmo-3').kind === 'none', 'a name merely containing o3 is not the o-series')

check(M.launchedParser({ extra_args: ['--reasoning-parser', 'qwen3'] }) === 'qwen3', 'parser read from the space form')
check(M.launchedParser({ extra_args: ['--max-num-seqs', '4', '--reasoning-parser=qwen3'] }) === 'qwen3', 'parser read from the = form')
check(M.launchedParser({ custom_command: ['vllm', 'serve', 'x', '--reasoning-parser', 'deepseek_r1'] }) === 'deepseek_r1', 'parser read from a custom command')
check(M.launchedParser({ extra_args: [] }) === null && M.launchedParser({}) === null && M.launchedParser(null) === null, 'no flag, no field, no deployment: null')
check(M.launchedParser({ engine_options: { reasoning_parser: 'qwen4' } }) === 'qwen4', 'typed engine reasoning parser is read')
check(M.launchedParser({ engine_options: { reasoning_parser: null } }) === null, 'typed None is not a parser')
check(M.launchedParser({ engine_options: { reasoning_parser: 'qwen4' }, extra_args: ['--reasoning-parser=qwen3'] }) === 'qwen3', 'CLI parser overrides typed parser')
check(M.launchedParser({ engine_options: { reasoning_parser: 'qwen4' }, custom_command: ['vllm', 'serve', 'x'] }) === null, 'custom command does not inherit unused typed parser')

const dep = (model_id, extra_args = []) => ({ deployment_id: 'd', served_name: 'x', model_id, extra_args })
const localQwen3 = M.reasoningSetup('Qwen3-8B', dep('Qwen/Qwen3-8B'), false)
const remoteO3 = M.reasoningSetup('o3', null, true)
const gptOss = M.reasoningSetup('gpt-oss-20b', dep('openai/gpt-oss-20b', ['--reasoning-parser', 'openai_gptoss']), false)
const remoteQwen = M.reasoningSetup('qwen/qwen3-32b', null, true)
const remoteNone = M.reasoningSetup('mistral-small', null, true)
const localNone = M.reasoningSetup('tiny', dep('Qwen/Qwen2.5-0.5B-Instruct'), false)
const localQwen4 = M.reasoningSetup('alias', { ...dep('Qwen/Qwen4-27B'), engine_options: { reasoning_parser: 'qwen4' } }, false)
check(localQwen4.profile.family === 'Qwen4' && localQwen4.launchedParser === 'qwen4', 'Qwen4 typed deployment reaches chat setup')
check(M.requestOptions(localQwen4, 'low').thinking_token_budget === 1024 && !M.expectsInlineThinking(localQwen4, 'default'), 'typed Qwen4 parser enables caps and avoids treating content as inline thinking')
check(same(M.requestOptions(localQwen4, 'off'), { chat_template_kwargs: { enable_thinking: false, thinking: false } }), 'Qwen4 off sends both supported switch spellings')

check(localQwen3.local && localQwen3.profile.kind === 'toggle', 'a local deployment is profiled from its HF id, not its served name')
check(gptOss.launchedParser === 'openai_gptoss', 'the deployment launch flags reach the setup')
check(same(M.requestOptions(localQwen3, 'off'), { chat_template_kwargs: { enable_thinking: false, thinking: false } }), 'local off sends both template keys false')
check(same(M.requestOptions(localQwen3, 'on'), { chat_template_kwargs: { enable_thinking: true, thinking: true } }), 'local on sends both template keys true')
check(M.requestOptions(localQwen3, 'default') === undefined, 'default sends nothing')
check(same(M.requestOptions(remoteQwen, 'on'), { reasoning_effort: 'medium' }) && !('chat_template_kwargs' in M.requestOptions(remoteQwen, 'off')),
  'a template switch is never sent to a provider; on is reasoning_effort medium')
check(same(M.requestOptions(remoteNone, 'off'), { reasoning_effort: 'none' }), 'off on a provider is reasoning_effort none')
check(same(M.requestOptions(remoteNone, 'high'), { reasoning_effort: 'high' }), 'a level on any provider row is reasoning_effort')
check(same(M.requestOptions(gptOss, 'high'), { reasoning_effort: 'high' }), 'effort sends reasoning_effort')
check(same(M.requestOptions(gptOss, 'on'), { reasoning_effort: 'medium' }), 'on for an effort ladder is its middle level')
check(same(M.requestOptions(remoteO3, 'low'), { reasoning_effort: 'low' }), 'effort is sent to a provider o-series row')

const qwenWithParser = M.reasoningSetup('x', dep('Qwen/Qwen3-8B', ['--reasoning-parser', 'qwen3']), false)
const r1 = M.reasoningSetup('x', dep('deepseek-ai/DeepSeek-R1-0528'), false)

check(same(M.requestOptions(localQwen3, 'medium'), { chat_template_kwargs: { enable_thinking: true, thinking: true }, reasoning_effort: 'medium' }),
  'a level without a parser turns thinking on and sends the level, but no token cap vLLM would refuse')
check(same(M.requestOptions(qwenWithParser, 'low'), { chat_template_kwargs: { enable_thinking: true, thinking: true }, reasoning_effort: 'low', thinking_token_budget: 1024 }),
  'a level with a parser adds the hard token cap')
const caps = ['minimal', 'low', 'medium', 'high', 'xhigh'].map((l) => M.THINKING_BUDGET[l])
check(caps.every((n, i) => i === 0 || n > caps[i - 1]) && M.requestOptions(qwenWithParser, 'xhigh').thinking_token_budget === M.THINKING_BUDGET.xhigh,
  `the caps rise with the level (${caps.join(' < ')})`)
check(same(M.requestOptions(qwenWithParser, 'max'), { chat_template_kwargs: { enable_thinking: true, thinking: true }, reasoning_effort: 'max' }),
  'max is thinking on with no cap, even where a cap could be enforced')
check(same(M.requestOptions(remoteNone, 'xhigh'), { reasoning_effort: 'xhigh' }) && same(M.requestOptions(remoteNone, 'minimal'), { reasoning_effort: 'minimal' }),
  'a provider gets the level exactly as spelled')
check(!('thinking_token_budget' in M.requestOptions(gptOss, 'high')), 'an effort ladder reads the level natively and gets no cap')

check(same(M.THINKING_CHOICES, ['default', 'off', 'on', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']), 'every text model is offered off, on and every reasoning_effort level vLLM accepts')

check(M.expectsInlineThinking(localQwen3, 'high'), 'a level is thinking on')
check(M.expectsInlineThinking(localQwen3, 'default') && M.expectsInlineThinking(localQwen3, 'on'), 'a default-on Qwen3 without a parser is read as starting inside the block')
check(!M.expectsInlineThinking(localQwen3, 'off'), 'not when thinking was switched off')
check(!M.expectsInlineThinking(qwenWithParser, 'on'), 'not when the server parser takes the block out first')
check(M.expectsInlineThinking(r1, 'default'), 'an always-thinking model is')
check(!M.expectsInlineThinking(remoteQwen, 'default') && !M.expectsInlineThinking(localNone, 'on') && !M.expectsInlineThinking(gptOss, 'high'),
  'not for a provider row, an unknown family, or an effort ladder')
check(M.describeSetup(localQwen3) === 'Thinking: Qwen3 switch (enable_thinking, model default on) · levels send reasoning_effort only — a token cap needs --reasoning-parser · parser: none — reasoning arrives inline', 'head sentence for a local Qwen3 without a parser')
check(M.describeSetup(qwenWithParser) === 'Thinking: Qwen3 switch (enable_thinking, model default on) · levels cap thinking: minimal 256 · low 1k · medium 4k · high 16k · xhigh 32k · max uncapped · parser: qwen3', 'head sentence for a local Qwen3 with a parser')
check(M.describeSetup(gptOss) === 'Thinking: gpt-oss effort ladder low · medium · high (reasoning_effort), on is medium, no off · parser: openai_gptoss', 'head sentence for gpt-oss with its parser')
check(M.describeSetup(remoteNone) === 'Thinking: through a provider — off · on · levels send reasoning_effort (none · medium · the level as spelled); the provider decides whether it takes the level and shows its thinking', 'head sentence for an unknown provider model')
check(M.describeSetup(remoteQwen).startsWith('Thinking: Qwen3 through a provider'), 'a provider row still names a family it recognises')
check(M.suggestedParser(localQwen3) === 'qwen3' && M.suggestedParser(localNone) === '<name>', 'suggested parser from the family, placeholder when unknown')

done()
