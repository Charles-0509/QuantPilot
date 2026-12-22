import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import type { MarketDataInfo } from '../types'

export function useMarketDataInfo() {
  return useQuery({
    queryKey: ['market-data-info'],
    queryFn: () => api<MarketDataInfo>('/api/brokers/market-data'),
    staleTime: 60000,
  })
}
