import type { SubjectSummary } from '../../../api/types'

// The profiler agent's stored findings — a raw JSON dict, so keys stay snake_case.
// Empty ({}) until the repo has been profiled.
export interface RepoProfile {
  stack_summary?: string
  languages?: string[]
  frameworks?: string[]
  package_managers?: string[]
  verification?: {
    test_commands?: { command: string; ci_check: string | null }[]
    lint_commands?: { command: string; ci_check: string | null }[]
    typecheck_commands?: { command: string; ci_check: string | null }[]
  }
  recommended_skills?: string[]
  // The rig's setup script and its size, from the repo's config.yml.
  rig?: { setup: string; cpu?: number; memory_gb?: number }
}

// Where a repo's profiling stands. Derived here from what the repo carries and
// what its runs say — the platform answers the run half on the repo's own board.
export type RepoProfileStatus = 'unprofiled' | 'running' | 'ready' | 'failed'

export interface ProjectRepo extends SubjectSummary {
  fullName: string
  purpose: string | null
  profile: RepoProfile
  // The operator's machine for the rig ('' lets the size pick), and the machine that
  // the rig runs on ('' with no machines declared, or none that fits).
  rigMachine: string
  resolvedRigMachine: string
  createdAt: string
}

export interface Project {
  id: number
  name: string
  createdAt: string
  updatedAt: string
  repos: ProjectRepo[]
}

export interface ProjectsResponse {
  projects: Project[]
  // The installation's machines, the cheaper first.
  machines: { value: string; label: string }[]
  // The machine that configuration pins for every rig, or ''.
  rigPin: string
}

export interface CreateProjectRequest {
  name: string
}

export interface UpdateProjectRequest {
  name?: string | null
}

export interface AddProjectRepoRequest {
  fullName: string
  purpose?: string | null
}

export interface UpdateProjectRepoRequest {
  purpose?: string | null
  rigMachine?: string
}

export interface GitHubRepo {
  fullName: string
  description: string | null
}

export interface GitHubReposResponse {
  repos: GitHubRepo[]
}
