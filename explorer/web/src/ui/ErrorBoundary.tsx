import { Component, type ReactNode } from 'react'
import { ErrorState } from './Async'

/** Keeps a view that throws from taking the rest of the app with it. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  override state = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  override render() {
    const { error } = this.state
    return error ? <ErrorState error={error} onRetry={() => this.setState({ error: null })} /> : this.props.children
  }
}
