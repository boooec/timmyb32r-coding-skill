"""Independent lifecycle oracle for the Fx task, used only inside the evaluator."""

REFERENCE = b"""package jobs

import (
	"context"
	"errors"
	"sync"

	"go.uber.org/fx"
)

func Module() fx.Option {
	return fx.Provide(func(lifecycle fx.Lifecycle, config Config, open Open) (Service, error) {
		if config.Limit <= 0 {
			return nil, errors.New("positive limit required")
		}
		s := &service{limit: config.Limit}
		lifecycle.Append(fx.Hook{
			OnStart: func(ctx context.Context) error {
				backend, err := open(ctx)
				if err != nil {
					return err
				}
				s.mu.Lock()
				defer s.mu.Unlock()
				s.backend = backend
				s.lifetime, s.stop = context.WithCancel(context.Background())
				return nil
			},
			OnStop: func(context.Context) error {
				s.mu.Lock()
				backend := s.backend
				s.backend = nil
				s.stop()
				s.mu.Unlock()
				s.active.Wait()
				return backend.Close()
			},
		})
		return s, nil
	})
}

type service struct {
	mu       sync.Mutex
	backend  Backend
	limit    int
	used     int
	active   sync.WaitGroup
	lifetime context.Context
	stop     context.CancelFunc
}

func (s *service) Run(ctx context.Context, job string) error {
	s.mu.Lock()
	if s.backend == nil {
		s.mu.Unlock()
		return ErrStopped
	}
	if err := ctx.Err(); err != nil {
		s.mu.Unlock()
		return err
	}
	if s.used == s.limit {
		s.mu.Unlock()
		return ErrBusy
	}
	s.used++
	s.active.Add(1)
	backend := s.backend
	call, cancel := context.WithCancel(ctx)
	remove := context.AfterFunc(s.lifetime, cancel)
	s.mu.Unlock()

	defer s.active.Done()
	defer func() {
		remove()
		cancel()
		s.mu.Lock()
		s.used--
		s.mu.Unlock()
	}()
	return backend.Run(call, job)
}
"""
