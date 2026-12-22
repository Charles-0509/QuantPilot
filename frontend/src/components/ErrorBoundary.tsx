import { Component, type ErrorInfo, type ReactNode } from 'react'
import { ErrorPanel } from './UI'

interface ErrorBoundaryProps {
  children: ReactNode
  resetKey?: string
  title?: string
  homeLabel?: string
  homeTo?: string
  onReset?: () => void
  fullPage?: boolean
}

interface ErrorBoundaryState {
  error: Error | null
}

export default class ErrorBoundary extends Component<
  ErrorBoundaryProps,
  ErrorBoundaryState
> {
  state: ErrorBoundaryState = { error: null }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[QuantPilot ErrorBoundary]', error, info.componentStack)
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null })
    }
  }

  private handleRetry = () => {
    this.setState({ error: null })
    this.props.onReset?.()
  }

  render() {
    if (this.state.error) {
      const panel = (
        <ErrorPanel
          title={this.props.title || '页面渲染异常'}
          error={this.state.error}
          onRetry={this.handleRetry}
          retryLabel="重试"
          secondaryAction={{
            label: this.props.homeLabel || '返回总览',
            to: this.props.homeTo || '/',
            onClick: () => this.setState({ error: null }),
          }}
          layout="centered"
        />
      )

      if (this.props.fullPage) {
        return <div className="root-error-shell">{panel}</div>
      }
      return panel
    }

    return this.props.children
  }
}
