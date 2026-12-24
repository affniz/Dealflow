import { screen } from "@testing-library/react"
import { expect, it } from "vitest"

import type { ActivityPublic, TimelineItem, UserPublic } from "@/client/types.gen"
import { Timeline } from "@/components/deals/Timeline"
import { AuthContext } from "@/lib/auth"
import { mockApi } from "@/test/api"
import { renderWithApp } from "@/test/render"

function task(id: number, owner_id: number, subject: string): TimelineItem {
  const activity = {
    id,
    owner_id,
    subject,
    type: "task",
    done: false,
    created_at: "2026-11-24T10:00:00Z",
    updated_at: "2026-11-24T10:00:00Z",
  } as ActivityPublic
  return { kind: "activity", at: activity.created_at, activity }
}

function renderAs(role: UserPublic["role"]) {
  mockApi({})
  const auth = {
    user: { id: 7, email: "arjun@example.com", role } as UserPublic,
    isLoading: false,
    isAuthenticated: true,
    login: async () => {},
    logout: async () => {},
  }
  renderWithApp(
    <AuthContext.Provider value={auth}>
      <Timeline
        items={[task(1, 7, "My task"), task(2, 8, "Their task")]}
        stageName={() => "Lead"}
        canWrite
      />
    </AuthContext.Provider>,
  )
}

it("lets an agent change only their own activities on a deal", () => {
  renderAs("agent")
  expect(screen.getByRole("button", { name: "My task" })).toBeEnabled()
  expect(screen.getByRole("button", { name: "Their task" })).toBeDisabled()
  const [mine, theirs] = screen.getAllByRole("checkbox")
  expect(mine).toBeEnabled()
  expect(theirs).toBeDisabled()
})

it("lets an admin change anyone's", () => {
  renderAs("admin")
  expect(screen.getByRole("button", { name: "Their task" })).toBeEnabled()
})
