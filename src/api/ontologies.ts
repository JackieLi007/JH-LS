export type OntologyAttribute = {
  name: string
  type: string
}

export type OntologyNodeType = {
  id: string
  name: string
  attributes?: OntologyAttribute[]
}

export type OntologyRelationType = {
  id: string
  name: string
  sourceType: string
  targetType: string
}

export type OntologyDefinition = {
  name: string
  nodeTypes: OntologyNodeType[]
  relationTypes: OntologyRelationType[]
}

export type OntologyVersion = {
  number: number
  savedAt: string
}

export type OntologySummary = {
  id: string
  name: string
  latestVersion: number
  updatedAt: string
}

export type OntologyDetail = OntologySummary & {
  versions: OntologyVersion[]
  version: OntologyVersion & Pick<OntologyDefinition, 'nodeTypes' | 'relationTypes'>
}

const basePath = '/api/ontologies'

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: 'same-origin',
    cache: 'no-store',
    ...options,
  })
  const payload = await response.json().catch(() => null)
  if (!response.ok || !payload) {
    throw new Error(payload?.message || `本体服务请求失败（${response.status}）`)
  }
  return payload as T
}

export async function listOntologies(): Promise<OntologySummary[]> {
  const result = await request<{ ontologies: OntologySummary[] }>(basePath)
  return result.ontologies
}

export function getOntology(id: string, version?: number): Promise<OntologyDetail> {
  const query = version === undefined ? '' : `?version=${version}`
  return request(`${basePath}/${encodeURIComponent(id)}${query}`)
}

export function saveOntology(
  definition: OntologyDefinition,
  revision?: { id: string; expectedVersion: number },
): Promise<OntologyDetail> {
  return request(revision ? `${basePath}/${encodeURIComponent(revision.id)}` : basePath, {
    method: revision ? 'PUT' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...definition, expectedVersion: revision?.expectedVersion }),
  })
}
