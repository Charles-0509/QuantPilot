import { ArrowLeft, Compass, Home } from 'lucide-react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { Button, Card } from '../components/UI'

export default function NotFound() {
  const location = useLocation()
  const navigate = useNavigate()

  return (
    <Card className="error-panel-centered not-found-panel">
      <div className="not-found-icon" aria-hidden="true">
        <Compass size={24} />
      </div>
      <p className="eyebrow">404 / NOT FOUND</p>
      <h1 className="not-found-title">页面不存在</h1>
      <p className="error-panel-message">
        未找到路径 <code>{location.pathname}</code>{' '}
        对应的控制台页面，链接可能已失效或地址有误。
      </p>
      <div className="error-panel-actions">
        <Link to="/">
          <Button variant="primary">
            <Home size={14} />
            返回总览
          </Button>
        </Link>
        <Button variant="ghost" type="button" onClick={() => navigate(-1)}>
          <ArrowLeft size={14} />
          返回上一页
        </Button>
      </div>
    </Card>
  )
}
