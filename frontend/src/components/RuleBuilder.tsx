import { Braces, GitBranchPlus, Plus, Trash2 } from 'lucide-react'
import type { Condition, ConditionGroup, Operand } from '../types'
import { Button, Field } from './UI'
import {
  INDICATOR_CATALOG,
  getDefaultIndicatorParams,
  getIndicatorSpec,
  resolveIndicatorField,
} from './indicatorCatalog'
import { formatConditionLabel, operatorLabel } from './ruleBuilderHelpers'

const operators = [
  '>',
  '>=',
  '<',
  '<=',
  '==',
  'crosses_above',
  'crosses_below',
] as const

function defaultCondition(): Condition {
  const base: Pick<Condition, 'left' | 'operator' | 'right'> = {
    left: { kind: 'price', field: 'close', offset: 0 },
    operator: '>',
    right: {
      kind: 'indicator',
      indicator: 'SMA',
      field: 'value',
      params: { period: 20 },
      offset: 0,
    },
  }
  return {
    type: 'condition',
    ...base,
    label: formatConditionLabel(base),
  }
}

export default function RuleBuilder({
  value,
  onChange,
  title,
  disabled = false,
}: {
  value: ConditionGroup
  onChange: (group: ConditionGroup) => void
  title: string
  disabled?: boolean
}) {
  return (
    <div className="condition-builder">
      <div className="form-section-title">
        <div>
          <h3>{title}</h3>
          <p>条件只读取已经完成的K线；上穿和下穿会同时检查前一根K线。</p>
        </div>
      </div>
      <GroupEditor
        value={value}
        onChange={onChange}
        depth={0}
        disabled={disabled}
      />
    </div>
  )
}

function GroupEditor({
  value,
  onChange,
  depth,
  onRemove,
  disabled = false,
}: {
  value: ConditionGroup
  onChange: (group: ConditionGroup) => void
  depth: number
  onRemove?: () => void
  disabled?: boolean
}) {
  const updateChild = (index: number, child: Condition | ConditionGroup) => {
    const children = [...value.children]
    children[index] = child
    onChange({ ...value, children })
  }
  const removeChild = (index: number) =>
    onChange({
      ...value,
      children: value.children.filter((_, i) => i !== index),
    })
  return (
    <div className={`condition-group ${depth ? 'nested' : ''}`}>
      <div className="condition-group-header">
        <div className="condition-group-actions">
          <Braces size={15} color="#a775ff" />
          <select
            disabled={disabled}
            value={value.op}
            onChange={(e) =>
              onChange({ ...value, op: e.target.value as 'AND' | 'OR' })
            }
          >
            <option value="AND">全部满足 AND</option>
            <option value="OR">任一满足 OR</option>
          </select>
          <button
            type="button"
            disabled={disabled}
            aria-pressed={value.negate}
            className={`badge ${value.negate ? 'badge-warning' : 'badge-neutral'}`}
            onClick={() => onChange({ ...value, negate: !value.negate })}
          >
            {value.negate ? '已取反 NOT' : '取反'}
          </button>
        </div>
        <div className="condition-group-actions">
          <Button
            type="button"
            variant="ghost"
            disabled={disabled}
            onClick={() =>
              onChange({
                ...value,
                children: [...value.children, defaultCondition()],
              })
            }
          >
            <Plus size={13} />
            条件
          </Button>
          {depth < 3 && (
            <Button
              type="button"
              variant="ghost"
              disabled={disabled}
              onClick={() =>
                onChange({
                  ...value,
                  children: [
                    ...value.children,
                    {
                      type: 'group',
                      op: 'AND',
                      negate: false,
                      children: [defaultCondition()],
                    },
                  ],
                })
              }
            >
              <GitBranchPlus size={13} />
              分组
            </Button>
          )}
          {onRemove && (
            <Button
              type="button"
              variant="danger"
              className="icon-button"
              disabled={disabled}
              aria-label="删除分组"
              title="删除分组"
              onClick={onRemove}
            >
              <Trash2 size={14} />
            </Button>
          )}
        </div>
      </div>
      {value.children.length === 0 && (
        <div className="warning-callout">
          这个分组没有条件，因此永远不会触发。
        </div>
      )}
      {value.children.map((child, index) =>
        child.type === 'group' ? (
          <GroupEditor
            key={index}
            value={child}
            depth={depth + 1}
            disabled={disabled}
            onChange={(next) => updateChild(index, next)}
            onRemove={() => removeChild(index)}
          />
        ) : (
          <ConditionEditor
            key={index}
            value={child}
            disabled={disabled}
            onChange={(next) => updateChild(index, next)}
            onRemove={() => removeChild(index)}
          />
        ),
      )}
    </div>
  )
}

function ConditionEditor({
  value,
  onChange,
  onRemove,
  disabled = false,
}: {
  value: Condition
  onChange: (condition: Condition) => void
  onRemove: () => void
  disabled?: boolean
}) {
  const updateRule = (
    patch: Partial<Pick<Condition, 'left' | 'operator' | 'right'>>,
  ) => {
    const next: Condition = { ...value, ...patch }
    const prevAuto = formatConditionLabel(value)
    const currentLabel = value.label || ''
    if (!currentLabel.trim() || currentLabel === prevAuto) {
      next.label = formatConditionLabel(next)
    }
    onChange(next)
  }
  return (
    <div className="condition-row">
      <OperandEditor
        value={value.left}
        disabled={disabled}
        onChange={(left) => updateRule({ left })}
      />
      <Field label="比较关系">
        <select
          disabled={disabled}
          value={value.operator}
          onChange={(e) =>
            updateRule({ operator: e.target.value as Condition['operator'] })
          }
        >
          {operators.map((operator) => (
            <option key={operator} value={operator}>
              {operatorLabel(operator)}
            </option>
          ))}
        </select>
      </Field>
      <OperandEditor
        value={value.right}
        disabled={disabled}
        onChange={(right) => updateRule({ right })}
      />
      <Button
        type="button"
        variant="danger"
        className="icon-button"
        disabled={disabled}
        aria-label="删除条件"
        title="删除条件"
        onClick={onRemove}
      >
        <Trash2 size={14} />
      </Button>
      <div style={{ gridColumn: '1 / -1' }}>
        <input
          disabled={disabled}
          value={value.label || ''}
          placeholder="条件说明，例如：价格突破20周期高点"
          onChange={(e) => onChange({ ...value, label: e.target.value })}
        />
      </div>
    </div>
  )
}

function OperandEditor({
  value,
  onChange,
  disabled = false,
}: {
  value: Operand
  onChange: (operand: Operand) => void
  disabled?: boolean
}) {
  const kind = value.kind
  const params = value.params || {}
  const indicator = value.indicator || 'SMA'
  const spec = getIndicatorSpec(indicator)
  const resolvedField = resolveIndicatorField(indicator, value.field)
  const setKind = (next: Operand['kind']) => {
    if (next === 'number') onChange({ kind: 'number', value: 0, offset: 0 })
    else if (next === 'price')
      onChange({ kind: 'price', field: 'close', offset: 0 })
    else {
      const defaultSpec = getIndicatorSpec('SMA')
      onChange({
        kind: 'indicator',
        indicator: 'SMA',
        field: defaultSpec?.defaultField || 'value',
        params: getDefaultIndicatorParams('SMA'),
        offset: 0,
      })
    }
  }
  const setParam = (key: string, raw: string) =>
    onChange({ ...value, params: { ...params, [key]: Number(raw) } })
  const setBooleanParam = (key: string, checked: boolean) =>
    onChange({ ...value, params: { ...params, [key]: checked } })
  return (
    <div className="operand-editor">
      <Field label="类型">
        <select
          disabled={disabled}
          value={kind}
          onChange={(e) => setKind(e.target.value as Operand['kind'])}
        >
          <option value="price">价格字段</option>
          <option value="indicator">技术指标</option>
          <option value="number">常数</option>
        </select>
      </Field>
      {kind === 'price' && (
        <Field label="字段">
          <select
            disabled={disabled}
            value={value.field || 'close'}
            onChange={(e) => onChange({ ...value, field: e.target.value })}
          >
            <option value="open">开盘价</option>
            <option value="high">最高价</option>
            <option value="low">最低价</option>
            <option value="close">收盘价</option>
            <option value="volume">成交量</option>
          </select>
        </Field>
      )}
      {kind === 'number' && (
        <Field label="数值">
          <input
            disabled={disabled}
            type="number"
            value={value.value ?? 0}
            onChange={(e) =>
              onChange({ ...value, value: Number(e.target.value) })
            }
          />
        </Field>
      )}
      {kind === 'indicator' && (
        <>
          <Field label="指标">
            <select
              disabled={disabled}
              value={indicator}
              onChange={(e) => {
                const next = e.target.value
                const nextSpec = getIndicatorSpec(next)
                onChange({
                  ...value,
                  indicator: next,
                  field: nextSpec?.defaultField || 'value',
                  params: getDefaultIndicatorParams(next),
                })
              }}
            >
              {INDICATOR_CATALOG.map((item) => (
                <option key={item.code} value={item.code}>
                  {item.label} ({item.code})
                </option>
              ))}
            </select>
          </Field>
          {spec && <p className="indicator-hint">{spec.description}</p>}
          <div className="param-input">
            {spec
              ? spec.params
                  .filter((param) => param.type === 'number')
                  .map((param) => {
                    const current = params[param.key]
                    const displayVal =
                      typeof current === 'number' ? current : param.defaultValue
                    return (
                      <Field label={param.label} key={param.key}>
                        <input
                          disabled={disabled}
                          type="number"
                          step={param.step || '1'}
                          value={String(displayVal)}
                          onChange={(e) => setParam(param.key, e.target.value)}
                        />
                      </Field>
                    )
                  })
              : Object.entries(params)
                  .filter(([, val]) => typeof val === 'number')
                  .map(([key, val]) => (
                    <Field label={key} key={key}>
                      <input
                        disabled={disabled}
                        type="number"
                        step={
                          key === 'multiplier' || key === 'std' ? '0.1' : '1'
                        }
                        value={String(val)}
                        onChange={(e) => setParam(key, e.target.value)}
                      />
                    </Field>
                  ))}
            {spec && spec.outputs.length > 0 && (
              <Field label="输出">
                <select
                  className="indicator-output-select"
                  disabled={disabled}
                  value={resolvedField}
                  onChange={(e) =>
                    onChange({ ...value, field: e.target.value })
                  }
                >
                  {spec.outputs.map((output) => (
                    <option key={output.value} value={output.value}>
                      {output.label}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            {spec &&
              spec.params
                .filter((param) => param.type === 'boolean')
                .map((param) => {
                  const current = params[param.key]
                  const checked =
                    typeof current === 'boolean' ? current : param.defaultValue
                  return (
                    <label
                      className={`param-checkbox ${disabled ? 'disabled' : ''}`}
                      key={param.key}
                    >
                      <input
                        type="checkbox"
                        disabled={disabled}
                        checked={checked}
                        onChange={(e) =>
                          setBooleanParam(param.key, e.target.checked)
                        }
                      />
                      <span>{param.label}</span>
                    </label>
                  )
                })}
          </div>
        </>
      )}
    </div>
  )
}
