import PreviewApp from './PreviewApp';
import RealApp from './RealApp';

export default function App() {
  return import.meta.env.VITE_DEMO_ONLY === '1' || new URLSearchParams(location.search).get('demo') === '1' ? <PreviewApp /> : <RealApp />;
}
