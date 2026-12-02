import { Link } from 'react-router-dom'
import { Compass, Home } from 'lucide-react'
import { Button } from '@/components/ui/button'

export default function NotFoundPage() {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-10 text-center">
      <Compass className="h-12 w-12 text-muted-foreground" aria-hidden />
      <h1 className="text-2xl font-semibold">404 — page not found</h1>
      <p className="max-w-md text-sm text-muted-foreground">The page you are looking for does not exist or has moved. Check the address, or head back to the overview.</p>
      <Button asChild><Link to="/"><Home className="h-4 w-4" /> Back to overview</Link></Button>
    </div>
  )
}
