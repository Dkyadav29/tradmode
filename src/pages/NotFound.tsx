import { Link } from 'react-router-dom'
import { Compass } from 'lucide-react'
import { Card } from '@/components/ui/primitives'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/common'

export default function NotFound() {
  return (
    <Card>
      <EmptyState icon={<Compass />} title="Page not found" description="That page doesn’t exist." action={<Button size="sm" asChild><Link to="/">Back to dashboard</Link></Button>} />
    </Card>
  )
}
