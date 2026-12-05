import { useSearchParams } from 'react-router-dom'
import { Badge } from '@/components/ui/badge'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { PageHeader } from '@/components/common/blocks'
import { AnalyticsTab, CompareTab, SqlTab, StorageTab } from '@/features/delta/CompareAnalyticsStorageSqlTabs'
import { FilesTab, VectorsTab } from '@/features/delta/FilesVectorsTabs'
import { HistoryTab } from '@/features/delta/HistoryTab'
import { LogTab } from '@/features/delta/LogTab'
import { OverviewTab, SchemaTab } from '@/features/delta/OverviewSchemaTabs'
import { PlannerTab } from '@/features/delta/PlannerTab'
import { useTableRef } from '@/hooks/useTable'
import { useSelectedSnapshot } from '@/stores'

export const DELTA_TABS = [
  { id: 'overview', label: 'Overview' }, { id: 'history', label: 'History' }, { id: 'log', label: 'Log files' }, { id: 'schema', label: 'Schema' }, { id: 'files', label: 'Files' },
  { id: 'vectors', label: 'Deletion vectors' }, { id: 'compare', label: 'Compare' }, { id: 'analytics', label: 'Analytics' }, { id: 'storage', label: 'Storage' },
  { id: 'planner', label: 'What-if planner' }, { id: 'sql', label: 'SQL' },
] as const
type TabId = (typeof DELTA_TABS)[number]['id']

/** Delta Lake explorer: one workspace for browsing the transaction log, files, deletion vectors, comparisons and what-if planners. */
export default function DeltaPage() {
  const ref = useTableRef()
  const [sp, setSp] = useSearchParams()
  const [selected] = useSelectedSnapshot(ref)
  const raw = sp.get('tab')
  const tab: TabId = DELTA_TABS.some((t) => t.id === raw) ? (raw as TabId) : 'overview'
  const setTab = (next: string) => { const n = new URLSearchParams(sp); n.set('tab', next); setSp(n, { replace: true }) }
  return (
    <div className="space-y-3 p-4">
      <PageHeader title="Delta Explorer" description="Browse the transaction log, files and deletion vectors of this Delta Lake table, compare versions, and simulate OPTIMIZE, VACUUM and DELETE before running them."
        actions={selected ? <Badge variant="info">viewing version {selected}</Badge> : <Badge variant="outline">current version</Badge>} />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="h-auto flex-wrap" aria-label="Delta explorer sections">
          {DELTA_TABS.map((t) => <TabsTrigger key={t.id} value={t.id}>{t.label}</TabsTrigger>)}
        </TabsList>
        <TabsContent value="overview"><OverviewTab tableRef={ref} /></TabsContent>
        <TabsContent value="history"><HistoryTab tableRef={ref} /></TabsContent>
        <TabsContent value="log"><LogTab tableRef={ref} /></TabsContent>
        <TabsContent value="schema"><SchemaTab tableRef={ref} /></TabsContent>
        <TabsContent value="files"><FilesTab tableRef={ref} version={selected} /></TabsContent>
        <TabsContent value="vectors"><VectorsTab tableRef={ref} version={selected} /></TabsContent>
        <TabsContent value="compare"><CompareTab tableRef={ref} version={selected} /></TabsContent>
        <TabsContent value="analytics"><AnalyticsTab tableRef={ref} version={selected} /></TabsContent>
        <TabsContent value="storage"><StorageTab tableRef={ref} /></TabsContent>
        <TabsContent value="planner"><PlannerTab tableRef={ref} version={selected} /></TabsContent>
        <TabsContent value="sql"><SqlTab tableRef={ref} version={selected} /></TabsContent>
      </Tabs>
    </div>
  )
}
