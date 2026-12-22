package main

import "testing"

func TestPictureLossDropsQueuedDeltaAfterOverflow(t *testing.T) {
	fast, slow := &viewer{box: newMailbox()}, &viewer{box: newMailbox()}
	h := &hub{viewers: map[string]*viewer{"fast": fast, "slow": slow}, mirror: newMailbox()}
	h.activate("fast", fast)
	h.activate("slow", slow)
	pull := func(box *mailbox, expected *frame) {
		t.Helper()
		select {
		case got := <-box.queue:
			if got != expected {
				t.Fatalf("got %p, want %p", got, expected)
			}
		default:
			t.Fatal("expected one frame")
		}
	}

	key := &frame{Data: completeKey(), Key: true, Timestamp: 1}
	h.publish(key)
	pull(fast.box, key)
	pull(slow.box, key)
	pull(h.mirror, key)
	for i := uint32(2); i <= 3; i++ {
		p := &frame{Data: deltaBytes, Timestamp: i}
		h.publish(p)
		pull(fast.box, p)
		pull(h.mirror, p)
	}
	// Overflow leaves one older, normally decodable delta. PLI also means
	// the receiver's already transmitted references may no longer decode.
	if !slow.box.waiting || len(slow.box.queue) != 1 {
		t.Fatal("expected a queued delta when waiting after overflow")
	}
	slow.box.needKey()
	if len(slow.box.queue) != 0 || !slow.box.waiting {
		t.Fatal("PLI left a queued dependent picture while waiting for a keyframe")
	}
	p := &frame{Data: deltaBytes, Timestamp: 4}
	h.publish(p)
	pull(fast.box, p)
	pull(h.mirror, p)
	if len(slow.box.queue) != 0 {
		t.Fatal("PLI did not gate the requesting recipient")
	}
	next := &frame{Data: completeKey(), Key: true, Timestamp: 5}
	h.publish(next)
	slow.box.needKey()
	slow.box.needKey() // A second PLI shouldn't remove a pending IDR.
	pull(slow.box, next)
	pull(fast.box, next)
	pull(h.mirror, next)
	p = &frame{Data: deltaBytes, Timestamp: 6}
	h.publish(p)
	pull(fast.box, p)
	pull(slow.box, p)
	pull(h.mirror, p)
}

func TestPictureLossDoesNotReopenGateWithOlderQueuedIDR(t *testing.T) {
	fast, slow := &viewer{box: newMailbox()}, &viewer{box: newMailbox()}
	h := &hub{viewers: map[string]*viewer{"fast": fast, "slow": slow}, mirror: newMailbox()}
	h.activate("fast", fast)
	h.activate("slow", slow)

	pull := func(box *mailbox, expected *frame) {
		t.Helper()
		select {
		case got := <-box.queue:
			if got != expected {
				t.Fatalf("got frame %d, want %d", got.Timestamp, expected.Timestamp)
			}
		default:
			t.Fatalf("missing frame %d", expected.Timestamp)
		}
	}
	publish := func(timestamp uint32, key bool) *frame {
		t.Helper()
		f := &frame{Data: deltaBytes, Key: key, Timestamp: timestamp}
		if key {
			f.Data = completeKey()
		}
		h.publish(f)
		pull(fast.box, f)
		pull(h.mirror, f)
		return f
	}

	oldIDR := publish(1, true)
	publish(2, false) // Slow viewer still has I1, so it loses P2.
	if !slow.box.waiting || len(slow.box.queue) != 1 {
		t.Fatal("expected overflow to gate deltas while retaining I1")
	}

	// Keeping a decodable I1 cannot restore its still-missing P2.
	slow.box.needKey()
	slow.box.needKey() // Repeated feedback must not reopen the gate either.
	pull(slow.box, oldIDR)
	for _, timestamp := range []uint32{3, 4} {
		publish(timestamp, false)
		select {
		case got := <-slow.box.queue:
			t.Fatalf("forwarded P%d after known lost reference P2", got.Timestamp)
		default:
		}
		if !slow.box.waiting {
			t.Fatal("gate opened before a fresh independent picture")
		}
	}
	pull(slow.box, publish(5, true))
	pull(slow.box, publish(6, false))
}

func TestFreshIDRReplacesRetainedIDRAfterOverflowAndFeedback(t *testing.T) {
	box := newMailbox()
	box.put(&frame{Key: true, Timestamp: 1})
	box.put(&frame{Timestamp: 2})
	box.needKey()
	if !box.waiting {
		t.Fatal("older queued IDR must not clear known dependency loss")
	}
	fresh := &frame{Key: true, Timestamp: 3}
	box.put(fresh)
	if box.waiting {
		t.Fatal("fresh IDR did not reopen the gate")
	}
	select {
	case got := <-box.queue:
		if got != fresh {
			t.Fatal("mailbox did not replace the older IDR")
		}
	default:
		t.Fatal("fresh IDR missing")
	}
}

func TestLossHintsCoalesceAndKeyCancels(t *testing.T) {
	h := &hub{mirror: newMailbox(), syncNeeded: make(chan struct{}, 1)}
	box := newMailbox()
	box.onLoss = h.requestKey
	box.put(&frame{Key: true})
	<-box.queue
	box.put(&frame{})
	box.put(&frame{})
	if len(h.syncNeeded) != 1 {
		t.Fatal("missing overflow hint")
	}
	box.needKey()
	box.needKey()
	if len(h.syncNeeded) != 1 {
		t.Fatal("duplicate loss")
	}
	h.publish(&frame{Key: true, Data: completeKey()})
	if len(h.syncNeeded) != 0 {
		t.Fatal("stale request survived IDR")
	}
}
