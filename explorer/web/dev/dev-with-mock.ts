/** The dev server and the made-up API together: `npm run dev:mock`. */
import { startMock } from './mock-api.ts'

process.env.EXPLORER_API_URL = (await startMock()).url
const { createServer } = await import('vite')
const server = await createServer()
await server.listen()
server.printUrls()
