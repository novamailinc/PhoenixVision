Phoenix Vision 5.0.10 WhatsApp tasks, mouse guard fix

Zenas talks to Phoenix on WhatsApp and gives the tasks there. Phoenix sends screen, mouse, keyboard and swarm work to the PC through the relay and replies on WhatsApp. PC voice and the voice link are optional extras only. Neither one is required for navigation, typing, scrolling, window switching or swarm work, and no task waits on a microphone transcript.

Mouse guard fix: startup full takeover arms before Zenas finishes positioning his own mouse. In 5.0.9 that setup movement made the first Phoenix mouse move look like a takeover fight, so the PC refused it and disarmed with action count zero. The guard now syncs to the real cursor when no Phoenix action has run yet in the armed session. Once Phoenix has acted, external mouse movement still disarms at once. Regression test test_user_mouse_move_before_first_action_does_not_disarm covers the exact PC failure, and the existing takeover guard test still proves disarm after Phoenix has acted.

Screen, mouse, keyboard and each swarm agent keep working through the same relay action path, with fresh frame sight required for precise actions, duplicate commands executed at most once, and emergency stop disarming the session and the swarm.

Honest limit: physical PC mouse movement is final proof on Zenas PC after installing 5.0.10. No Windows settings change is expected.
