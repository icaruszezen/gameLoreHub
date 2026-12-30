import { useMemo, useState, type ReactNode } from 'react'
import { HeaderActionsContext } from './headerActionsContext'

export function HeaderActionsProvider({ children }: { children: ReactNode }) {
  const [actions, setActions] = useState<ReactNode>(null)

  const value = useMemo(
    () => ({
      actions,
      setActions,
    }),
    [actions],
  )

  return (
    <HeaderActionsContext.Provider value={value}>
      {children}
    </HeaderActionsContext.Provider>
  )
}
