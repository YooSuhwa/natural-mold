'use client'

import { ReactFlowProvider } from '@xyflow/react'

import { WorkflowCanvas, type CanvasProps } from './workflow-canvas'

export function WorkflowCanvasIsland(props: CanvasProps) {
  return (
    <ReactFlowProvider>
      <WorkflowCanvas {...props} />
    </ReactFlowProvider>
  )
}
