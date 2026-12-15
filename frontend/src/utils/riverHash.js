/** 河道页 hash 到步骤的纯映射；参考线锚点属于污染情景步骤内的配准面板。 */
export function riverStepForHash(hash, steps) {
  if (hash === '#river-alignment') {
    return (steps || []).find(step => step.state === 'pollution') || null
  }
  return (steps || []).find(step => hash === `#${step.id}`) || null
}
