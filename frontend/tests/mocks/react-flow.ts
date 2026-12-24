import { createElement, type ComponentType } from 'react'

type ReactFlowModule = typeof import('@xyflow/react')

interface FlowProps {
  nodes: { id: string; data: unknown }[]
  nodeTypes: Record<string, ComponentType<{ data: unknown }>>
}

export async function reactFlowWithOnly(id: string, importOriginal: () => Promise<unknown>) {
  return {
    ...((await importOriginal()) as ReactFlowModule),
    ReactFlow: ({ nodes, nodeTypes }: FlowProps) => {
      const node = nodes.find((candidate) => candidate.id === id)
      return node ? createElement(nodeTypes[id], { data: node.data }) : null
    },
  }
}
