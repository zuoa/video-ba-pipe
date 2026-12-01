import type { Edge, Node } from 'reactflow';
import type { ROIRegion } from '../components/ROIDrawer';

export function findUpstreamRoiRegions(nodeId: string, nodes: Node[], edges: Edge[], seen = new Set<string>()): ROIRegion[] {
  if (seen.has(nodeId)) return [];
  seen.add(nodeId);
  for (const edge of edges) {
    if (edge.target !== nodeId) continue;
    const upstream = nodes.find(node => node.id === edge.source);
    if (!upstream) continue;
    const type = upstream.data?.type || upstream.type;
    if (['roi', 'roi_draw'].includes(type || '') && upstream.data?.roiRegions?.length) {
      return upstream.data.roiRegions;
    }
    const regions = findUpstreamRoiRegions(upstream.id, nodes, edges, seen);
    if (regions.length) return regions;
  }
  return [];
}
