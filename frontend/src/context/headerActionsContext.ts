import { createContext, useContext, useEffect, type ReactNode } from 'react'

export interface HeaderActionsContextValue {
  actions: ReactNode
  setActions: (node: ReactNode) => void
  breadcrumbTail: string | null
  setBreadcrumbTail: (label: string | null) => void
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

export function useHeaderBreadcrumbTail(label: string | null): void {
  const ctx = useContext(HeaderActionsContext)
  const setBreadcrumbTail = ctx?.setBreadcrumbTail

  useEffect(() => {
    if (!setBreadcrumbTail) return
    setBreadcrumbTail(label)
    return () => {
      setBreadcrumbTail(null)
    }
  }, [setBreadcrumbTail, label])
}

export function useHeaderBreadcrumbTailValue(): string | null {
  const ctx = useContext(HeaderActionsContext)
  return ctx?.breadcrumbTail ?? null
}
