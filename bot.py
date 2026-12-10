"""VK hashtag photo archive + monitor + opt-in private-message delivery.

No scraping, private data access, browser automation, or automatic downloads.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, datetime, timezone

from storage import Store
from vk_core import Community, CommunitySetupError, Searcher, Settings, VkApiError, normalize_tag

LOG = logging.getLogger("vk_photo_archive")
UTC = timezone.utc
DAY = 86400
LOOKBACK = 2 * DAY

HELP = (
    "📸 VK Фотоархив — публичные фотографии по хештегам\n"
    "Отправь #tankix — начну искать доступный архив и присылать новые фото.\n"
    "Можно отправлять любой хештег, например #машины или #миасс.\n"
    "найти #tankix — до 5 последних фото без подписки\n"
    "архив #tankix — собрать доступные старые фото и присылать новые\n"
    "подписаться #tankix — получать только новые\n"
    "статус #tankix — прогресс архива и доставки\n"
    "повторить #tankix — повторить неудачные интервалы архива\n"
    "отписаться #tankix — отменить подписку\n"
    "подписки — список тегов\n"
    "пауза / продолжить — приостановить или возобновить доставку\n"
    "помощь — команды\n\n"
    "Бот ищет только публичные проиндексированные результаты VK API. "
    "Найти абсолютно все фото не гарантируется. Архив отправляется постепенно."
)


def dt(ts: int | None) -> str:
    return datetime.fromtimestamp(int(ts), UTC).strftime("%d.%m.%Y") if ts else "не установлено"


def search_failure(method: str, exc: Exception) -> str:
    """Describe a failed request without echoing upstream text or credentials."""
    if isinstance(exc, VkApiError):
        reason = {
            5: "поисковый токен недействителен или истёк",
            6: "превышена частота запросов; повторите позже",
            7: "недостаточно разрешений на метод",
            15: "доступ к методу запрещён",
            27: "этот тип токена не поддерживается методом",
            100: "VK отклонил параметры запроса",
            1051: "метод недоступен для текущего типа профиля",
        }.get(exc.code, "VK отклонил поисковый запрос")
        return f"{method}: VK API {exc.code} — {reason}."
    return f"{method}: сбой выполнения запроса ({type(exc).__name__})."


class ArchiveService:
    def __init__(self, cfg: Settings, store: Store, search: Searcher, community: Community):
        self.cfg, self.db, self.searcher, self.community = cfg, store, search, community
        self.stop = threading.Event()
        self._last_delivered: dict[int, float] = {}
        self.archive_from = int(datetime.strptime(cfg.archive_start, "%Y-%m-%d")
                                .replace(tzinfo=UTC).timestamp())

    def archive_one(self) -> bool:
        """Process one durable search window. Can resume after process restart."""
        w=self.db.next_window()
        if not w:
            return False
        tag,method=w["tag"],w["method"]
        try:
            ok,reason,pages=self.searcher.walk_window(
                method,tag,int(w["start_ts"]),int(w["end_ts"]),
                lambda photos: self.db.save_photos(tag,photos))
            result=self.db.finish_window(w["id"],ok,reason,self.cfg.min_window_seconds)
            LOG.info("Archive %s %s %s–%s: %s (%s pages)", tag,method,
                     dt(w["start_ts"]),dt(w["end_ts"]),result,pages)
        except VkApiError as e:
            # Permissions, invalid params, CAPTCHA are not bypassed; expose state to user.
            fatal=e.code in (5,7,9,10,14,15,17,27,100,1051)
            reason=search_failure(method,e)
            if fatal:
                self.db.block_method(tag,method,reason)
            else:
                self.db.fail_window(w["id"],reason,fatal=False)
            LOG.warning("Archive %s: %s",tag,reason)
        except Exception as e:
            self.db.fail_window(w["id"],search_failure(method,e),fatal=False)
            LOG.warning("Archive %s %s: %s",tag,method,type(e).__name__)
        return True

    def _scan_interval(self, method: str, tag: str, lo: int, hi: int,
                       *, depth: int = 0) -> bool:
        """Live scan; split dense intervals, never mark incomplete result as full."""
        ok, reason, _ = self.searcher.walk_window(method,tag,lo,hi,
                  lambda items:self.db.save_photos(tag,items))
        if ok:
            return True
        if hi-lo < self.cfg.min_window_seconds*2 or depth>=14:
            LOG.error("Partial live window %s %s [%s–%s]: %s",tag,method,lo,hi,reason)
            return False
        mid=(lo+hi)//2
        return (self._scan_interval(method,tag,lo,mid,depth=depth+1)
                and self._scan_interval(method,tag,mid,hi,depth=depth+1))

    def monitor_tag(self, tag: str) -> bool:
        """Scan every interval since last success (with overlap) to cover downtime."""
        now=int(time.time())
        last=self.db.last_monitor(tag)
        lo=max(0, (last-LOOKBACK) if last else (now-LOOKBACK))
        # Process in 1-day windows to reduce search-result truncation.
        cursor=lo
        while cursor < now:
            end=min(cursor+DAY,now)
            for method in Searcher.METHODS:
                try:
                    success=self._scan_interval(method,tag,cursor,end)
                except (RuntimeError, ValueError, VkApiError) as exc:
                    LOG.warning("Live scan %s failed: %s",tag,search_failure(method,exc))
                    return False
                if not success:
                    return False
            cursor=end
        self.db.mark_monitor(tag,now)
        return True

    def deliver_one(self, uid: int) -> bool:
        sent_today=self.db.daily_count(uid)
        if sent_today>=self.cfg.daily_photo_cap:
            return False
        current=time.monotonic()
        if current-self._last_delivered.get(uid,-1e10)<self.cfg.send_interval_seconds:
            return False
        batch_id=self.db.next_due_batch(uid)
        if batch_id is None:
            batch_id=self.db.prepare_batch(uid,min(self.cfg.send_batch_size,
                                                   self.cfg.daily_photo_cap-sent_today))
        if batch_id is None:
            return False
        batch=self.db.load_batch(batch_id)
        if not batch or batch["status"]!="pending" or not batch["photos"]:
            return False
        photos=batch["photos"]
        # Keep messages reasonably short and retain original post/photo links.
        caption=f"📸 {batch['tag']} — {len(photos)} фото\n"+"\n".join(
            f"{i+1}. https://vk.com/photo{p['photo_key']}"
            + (f" | {p['source_url']}" if p["source_url"]!=f"https://vk.com/photo{p['photo_key']}" else "")
            for i,p in enumerate(photos))
        attachment=",".join(
            "photo"+p["photo_key"]+("_"+p["access_key"] if p["access_key"] else "")
            for p in photos)
        try:
            self.community.send(batch["user_id"],batch["random_id"],
                                caption+("\n(Ссылки на оригиналы)" if batch["mode"]=="link" else ""),
                                None if batch["mode"]=="link" else attachment)
        except VkApiError as exc:
            if exc.code in (15,100) and batch["mode"]=="attachment":
                # The user can still receive links to public posts when VK denies reattaching.
                # Keep same random_id to avoid two separate deliveries after an ambiguous error.
                self.db.set_batch_mode(batch_id,"link")
                self.db.retry_batch(batch_id,str(exc),5)
            elif exc.code in (901,902,914):
                # Privacy settings / messages disabled. Never force delivery.
                self.db.retry_batch(batch_id,str(exc),3600,block_user=True)
            else:
                self.db.retry_batch(batch_id,str(exc),min(self.cfg.send_retry_max_seconds,
                   10 * 2**min(batch["attempts"],6)))
            LOG.warning("Delivery failed: %s",exc)
            return False
        except Exception as exc:
            # Network might have accepted the send; retry same persisted random_id.
            self.db.retry_batch(batch_id,type(exc).__name__,min(
                self.cfg.send_retry_max_seconds,10 * 2**min(batch["attempts"],6)))
            LOG.warning("Delivery retry scheduled: %s",type(exc).__name__)
            return False
        self.db.mark_batch_sent(batch_id)
        self._last_delivered[uid]=time.monotonic()
        LOG.info("Delivered %s photo(s) to user %s (tag %s)",len(photos),uid,batch["tag"])
        return True

    def reply(self, uid: int, text: str) -> None:
        try:
            import secrets
            self.community.send(uid,secrets.randbelow(2**31-1)+1,text)
        except Exception as exc:
            LOG.warning("Cannot reply to user %s: %s",uid,type(exc).__name__)

    def start_archive(self, uid: int, tag: str) -> None:
        """Explicit opt-in by sending a single hashtag or the archive command.

        Repeating the same hashtag is idempotent: the database keeps the
        existing archive windows and delivered-photo history intact.
        """
        action = self.db.subscribe(
            uid, tag, archive=True,
            max_tags=self.cfg.max_tags_per_user,
            archive_from=self.archive_from,
        )
        if action == "max":
            return self.reply(uid, f"Максимум {self.cfg.max_tags_per_user} подписок. "
                                   "Отмени ненужную: отписаться #хештег")
        self.db.reset_delivery_block(uid)
        if action == "exists":
            return self.reply(uid, f"✅ {tag} уже отслеживается: архив и новые фотографии.\n"
                                   f"Для прогресса: статус {tag}\n"
                                   f"Для остановки: отписаться {tag}")
        return self.reply(uid, f"✅ {tag}: архивный поиск запущен.\n"
                               f"Ищу доступные фотографии с {self.cfg.archive_start} и "
                               "слежу за новыми публикациями.\n"
                               "Найденное будет поступать в этот диалог пакетами "
                               "с учётом суточного лимита.\n"
                               f"Прогресс: статус {tag}\n"
                               f"Отключить: отписаться {tag}")

    def handle(self, uid: int, message: str) -> None:
        # A single hashtag is the primary workflow: no command prefix needed.
        # Avoid subscribing accidentally when the message merely contains a tag.
        raw_message = message.strip()
        if raw_message.startswith("#"):
            bare_tag = normalize_tag(raw_message)
            if bare_tag:
                return self.start_archive(uid, bare_tag)
            return self.reply(uid, "Отправь один хештег отдельным сообщением, например #tankix.\n"
                                   "Для нескольких хештегов отправь несколько сообщений.")
        words=raw_message.split(maxsplit=1)
        if not words:
            return self.reply(uid,HELP)
        cmd=words[0].lstrip("/!").casefold()
        param=words[1].strip() if len(words)>1 else ""
        if cmd in ("начать","start","помощь","help"):
            return self.reply(uid,HELP)
        if cmd in ("архив","archive"):
            tag=normalize_tag(param)
            if not tag:
                return self.reply(uid,"Пример: #tankix или архив #tankix")
            return self.start_archive(uid,tag)
        if cmd in ("подписаться","subscribe"):
            tag=normalize_tag(param)
            if not tag:
                return self.reply(uid,"Пример: подписаться #tankix")
            action=self.db.subscribe(uid,tag,archive=False,max_tags=self.cfg.max_tags_per_user)
            if action=="max":
                return self.reply(uid,f"Максимум {self.cfg.max_tags_per_user} подписок.")
            self.db.reset_delivery_block(uid)
            return self.reply(uid,f"✅ Подписка {tag}: только новые публикации."
                              " Для старых фото: архив " + tag)
        if cmd in ("статус","status"):
            tag=normalize_tag(param)
            if not tag:
                return self.reply(uid,"Пример: статус #tankix")
            s=self.db.archive_status(uid,tag)
            if not s["subscribed"]:
                return self.reply(uid,"Ты не подписан на "+tag)
            w=s["windows"]
            pending=w.get("pending",0)+w.get("running",0)
            partial=w.get("partial",0)+w.get("blocked",0)
            is_complete=(s["archive"] is not None and pending==0 and partial==0)
            result=("Завершён доступный обход" if is_complete
                    else "Есть неполные/заблокированные интервалы" if partial else
                    "Архивный поиск продолжается" if s["archive"] else "Только новые")
            info=(f"📊 {tag}\nРежим: {result}\n"
                  f"Найдено уникальных фото: {s['found']}\n"
                  f"Самая ранняя найденная публикация: {dt(s['earliest'])}\n"
                  f"Архив: выполнено {w.get('done',0)}, осталось {pending}, неполно {partial}\n"
                  f"В очереди для тебя: {s['pending']}\n"
                  f"Отправлено по тегу: {s['sent']}\n"
                  f"Последний успешный поиск новых: {dt(s['last_monitor'])}\n"
                  f"Лимит отправки: {self.cfg.daily_photo_cap} фото/сутки (UTC).\n"
                  "Выдача VK может быть неполной, даже если все интервалы обработаны.")
            if s["failures"]:
                info+="\nОшибка: "+s["failures"][0]["error"][:120]
            return self.reply(uid,info)
        if cmd in ("повторить","retry"):
            tag=normalize_tag(param)
            if not tag or not self.db.subscribe_status(uid,tag):
                return self.reply(uid,"Пример: повторить #tankix (после подписки)")
            n=self.db.retry_window_failures(tag)
            return self.reply(uid,f"Поставлено на повторную проверку: {n} интервалов.")
        if cmd in ("отписаться","unsubscribe"):
            tag=normalize_tag(param)
            if not tag:
                return self.reply(uid,"Пример: отписаться #tankix")
            ok=self.db.unsubscribe(uid,tag)
            return self.reply(uid,("Подписка отменена: " if ok else "Подписки нет: ")+tag)
        if cmd in ("подписки","list"):
            subs=self.db.list_subscriptions(uid)
            return self.reply(uid,"Твои подписки:\n"+"\n".join(
                t+(" (архив + новые)" if arch else " (новые)") for t,arch in subs)
                if subs else "Подписок пока нет.")
        if cmd in ("пауза","pause"):
            self.db.pause(uid,True)
            return self.reply(uid,"⏸ Отправка сообщений остановлена. Архивный поиск продолжается.")
        if cmd in ("продолжить","resume"):
            self.db.pause(uid,False)
            self.db.reset_delivery_block(uid)
            return self.reply(uid,"▶ Доставка возобновлена.")
        if cmd in ("найти","find"):
            tag=normalize_tag(param)
            if not tag:
                return self.reply(uid,"Пример: найти #tankix")
            all_photos={}
            errors=[]
            profile_denied=False
            for method in Searcher.METHODS:
                try:
                    page=self.searcher.search_page(method,tag,0,int(time.time())+1)
                    for p in self.searcher.extract(method,page,tag):
                        all_photos.setdefault(p.key,p)
                except Exception as exc:
                    reason=search_failure(method,exc)
                    errors.append(reason)
                    profile_denied |= isinstance(exc,VkApiError) and exc.code==1051
                    LOG.warning("Manual search %s: %s",tag,reason)
            details="\n"+"\n".join(errors) if errors else ""
            if profile_denied:
                details+=("\nВладельцу бота: уточните в поддержке VK доступ приложения "
                          "к этим методам. При наличии разрешённого поискового токена "
                          "замените его через Settings.cmd и перезапустите StartBot.cmd. "
                          "Работа сообщений сообщества не подтверждает доступ к поиску.")
            if len(errors)==len(Searcher.METHODS):
                return self.reply(uid,"Поиск не выполнен."+details)
            partial="\nПоиск выполнен частично."+details if errors else ""
            latest=sorted(all_photos.values(),key=lambda p:p.date,reverse=True)
            n=self.db.queue_manual(uid,tag,latest,limit=min(8,self.cfg.send_batch_size))
            if n:
                self.db.reset_delivery_block(uid)
                self.reply(uid,f"🔎 {tag}: {n} фото добавлено в очередь. "
                               "Это только первая страница поиска; весь архив: архив " + tag+partial)
            else:
                self.reply(uid,f"Для {tag} не нашлось новых доступных фотографий в первой выдаче. "
                               "Архивный поиск: архив " + tag+partial)
            return
        return self.reply(uid,"Неизвестная команда. Напиши «помощь».")

    def archive_worker(self):
        while not self.stop.is_set():
            if not self.archive_one():
                self.stop.wait(3)

    def monitor_worker(self):
        # Wait briefly after start; archive and messaging must remain independently usable.
        while not self.stop.is_set():
            for tag in self.db.all_tags():
                if self.stop.is_set(): break
                try:
                    self.monitor_tag(tag)
                except Exception:
                    LOG.exception("Мониторинг %s завершился с ошибкой",tag)
            self.stop.wait(self.cfg.poll_seconds)

    def send_worker(self):
        while not self.stop.is_set():
            for uid in self.db.available_users():
                if self.stop.is_set(): break
                try:
                    self.deliver_one(uid)
                except Exception:
                    LOG.exception("Ошибка отправки user=%s",uid)
            self.stop.wait(3)

    def serve(self):
        self.community.prepare()
        LOG.info("VK photo archive started, Long Poll access checked, group_id=%d",self.cfg.group_id)
        threads=[threading.Thread(target=self.archive_worker,daemon=True,name="archive"),
                 threading.Thread(target=self.monitor_worker,daemon=True,name="monitor"),
                 threading.Thread(target=self.send_worker,daemon=True,name="sender")]
        for t in threads: t.start()
        try:
            for msg in self.community.listen():
                uid=int(msg.get("from_id",0))
                if uid<=0 or msg.get("out") or int(msg.get("peer_id",0))!=uid:
                    continue
                try:
                    self.handle(uid,str(msg.get("text") or ""))
                except Exception:
                    LOG.exception("Ошибка обработки команды user=%s",uid)
                    self.reply(uid,"Не удалось обработать команду. Проверь настройки бота.")
        finally:
            self.stop.set()


def main():
    # The browser settings editor and this launcher use the same local file.
    from pathlib import Path
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name('.env'),override=True)
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    cfg=Settings.from_env()
    db=Store(cfg.database_path)
    service=ArchiveService(cfg,db,Searcher(cfg),Community(cfg))
    try:
        service.serve()
    except CommunitySetupError as error:
        LOG.error("%s",error)
        return 1
    except VkApiError as error:
        # Do not print the upstream message: it may contain request credentials.
        if error.method in ("groups.getTokenPermissions", "groups.getLongPollSettings", "groups.getLongPollServer"):
            LOG.error("VK не разрешил подключить бота: %s (код %d). Проверьте ключ сообщества, права manage и messages, "
                      "ID сообщества и включение Long Poll API с событием message_new. "
                      "Сохраните исправленные настройки и повторно запустите StartBot.cmd.",error.method,error.code)
        else:
            LOG.error("VK остановил работу бота (код %d). Проверьте доступ к API в настройках ключей.",error.code)
        return 1
    except KeyboardInterrupt:
        LOG.info("Бот остановлен.")
    finally:
        service.stop.set()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
