import { createContext, useContext, useEffect, type ReactNode } from 'react'

export interface HeaderActionsContextValue {
  actions: ReactNode
  setActions: (node: ReactNode) => void
}

export const HeaderActionsContext = createContext<HeaderActionsContextValue | null>(null)

export function useHeaderActions(node: ReactNode): void {
  const ctx = useContext(HeaderActionsContext)
  const setActions = ctx?.setActions

  useEffect(() => {
    if (!setActions) return
    setActions(node)
    return () => {
      setActions(null)
    }
  }, [setActions, node])
}

export function useHeaderActionsValue(): ReactNode {
  const ctx = useContext(HeaderActionsContext)
  return ctx?.actions ?? null
}
